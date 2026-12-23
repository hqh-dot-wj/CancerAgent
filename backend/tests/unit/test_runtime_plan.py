"""执行计划与图上的状态（docs/design/agent-v1.md 第 14.2、14.6 节）：层次、回复顺序、
在 S.text 处切模板、跳过传播、汇合、提前开始的回复节点。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.runtime.engine.plan import (
    PlanError,
    StreamSplit,
    body_refs,
    compile_plan,
    outer_refs,
    single_node_plan,
)
from app.runtime.engine.scheduler import EdgeState, GraphState, NodeState
from tests.helpers.runtime_fakes import graph_of

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}


def _answer(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def _template(node_id: str, text: str = "t") -> dict[str, Any]:
    return {"id": node_id, "type": "template", "config": {"template": text}}


def _if_else(node_id: str, *case_ids: str) -> dict[str, Any]:
    item = {"left": {"ref": ["start", "query"]}, "op": "not_empty"}
    cases = [{"id": case_id, "condition": {"items": [item]}} for case_id in case_ids]
    return {"id": node_id, "type": "if_else", "config": {"cases": cases}}


# ---------------------------------------------------------------- 编译


def test_layers_are_the_longest_path_and_answers_follow_them() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("a"), _template("b"), _answer("z_first", "1"), _answer("a_late", "2")],
        [("start", "a"), ("a", "b"), ("start", "z_first"), ("b", "a_late"), ("start", "a_late")],
    )
    plan = compile_plan(graph)
    assert dict(plan.layers) == {"start": 0, "a": 1, "b": 2, "z_first": 1, "a_late": 3}
    assert plan.answers == ("z_first", "a_late")
    assert plan.rank("a") < plan.rank("z_first")


def test_answers_on_the_same_layer_go_by_node_id() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _answer("b", "2"), _answer("a", "1")],
        [("start", "b"), ("start", "a")],
    )
    assert compile_plan(graph).answers == ("a", "b")


def test_edges_are_indexed_both_ways() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _if_else("check", "yes"), _template("t")],
        [("start", "check"), ("check", "yes", "t"), ("check", "else", "t")],
    )
    plan = compile_plan(graph)
    assert [plan.edges[i].handle for i in plan.incoming["t"]] == ["yes", "else"]
    assert plan.outgoing["check"] == plan.incoming["t"]
    assert plan.targets("check") == ("t", "t")
    assert plan.nodes["check"].handles == ("yes", "else")


def test_cycle_cannot_be_planned() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("a"), _template("b")],
        [("start", "a"), ("a", "b"), ("b", "a")],
    )
    with pytest.raises(PlanError):
        compile_plan(graph)


def test_inputs_list_every_variable_a_node_uses() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _template("t", "{{#sys.user_name#}}{{#start.query#}}{{#sys.user_name#}}"),
            _if_else("check", "yes"),
        ],
        [("start", "t"), ("t", "check")],
    )
    plan = compile_plan(graph)
    assert plan.inputs["t"] == (("sys", "user_name"), ("start", "query"))
    assert plan.inputs["check"] == (("start", "query"),)
    assert plan.inputs["start"] == ()


def test_end_node_and_conversation_variables_are_kept() -> None:
    task = graph_of(
        AgentKind.TASK,
        [START, {"id": "end", "type": "end", "config": {"outputs": []}}],
        [("start", "end")],
    )
    assert compile_plan(task).end_id == "end"
    chat = graph_of(AgentKind.CHAT, [START], [], conversation=[{"name": "topic", "type": "string"}])
    plan = compile_plan(chat)
    assert [variable.name for variable in plan.conversation] == ["topic"]
    assert plan.end_id is None


def test_container_scope_only_takes_its_own_nodes() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("outer"), {**_template("inner"), "parent_id": "loop"}],
        [("start", "outer")],
    )
    assert set(compile_plan(graph).nodes) == {"start", "outer"}
    assert set(compile_plan(graph, scope="loop").nodes) == {"inner"}
    assert compile_plan(graph, scope="loop").conversation == ()


# ---------------------------------------------------------------- 在 S.text 处切开


def test_answer_template_is_split_at_the_first_source_text() -> None:
    text = "你好{{#sys.user_name#}}：{{#llm.text#}}（{{#llm.text#}}）{{#t.output#}}"
    graph = graph_of(
        AgentKind.CHAT,
        [START, {"id": "llm", "type": "llm"}, _template("t"), _answer("ans", text)],
        [("start", "llm"), ("start", "t"), ("llm", "ans"), ("t", "ans")],
    )
    plan = compile_plan(graph)
    assert dict(plan.streams["ans"]) == {
        "llm": StreamSplit(
            prefix="你好{{#sys.user_name#}}：",
            suffix="（{{#llm.text#}}）{{#t.output#}}",
            prefix_refs=(("sys", "user_name"),),
        )
    }
    assert plan.stream_sources() == frozenset({"llm"})


@pytest.mark.parametrize("node_type", ["agent", "skill"])
def test_agent_and_skill_nodes_stream_too(node_type: str) -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, {"id": "source", "type": node_type}, _answer("ans", "{{#source.text#}}")],
        [("start", "source"), ("source", "ans")],
    )
    split = compile_plan(graph).streams["ans"]["source"]
    assert (split.prefix, split.suffix, split.prefix_refs) == ("", "", ())


@pytest.mark.parametrize(
    ("nodes", "edges"),
    [
        # 不是直接上游
        (
            [START, {"id": "llm", "type": "llm"}, _template("t"), _answer("ans", "{{#llm.text#}}")],
            [("start", "llm"), ("llm", "t"), ("t", "ans")],
        ),
        # 模板没引用 S.text
        (
            [START, {"id": "llm", "type": "llm"}, _answer("ans", "固定")],
            [("start", "llm"), ("llm", "ans")],
        ),
        # 不是智能体、大模型
        (
            [START, _template("t"), _answer("ans", "{{#t.output#}}")],
            [("start", "t"), ("t", "ans")],
        ),
        # 有失败分支：出口不止 out
        (
            [
                START,
                {"id": "llm", "type": "llm", "error_policy": {"on_error": "fail_branch"}},
                _answer("ans", "{{#llm.text#}}"),
            ],
            [("start", "llm"), ("llm", "ans")],
        ),
    ],
)
def test_answers_without_a_stream_source(nodes: list[Any], edges: list[Any]) -> None:
    plan = compile_plan(graph_of(AgentKind.CHAT, nodes, edges))
    assert dict(plan.streams["ans"]) == {}
    assert plan.stream_sources() == frozenset()


# ---------------------------------------------------------------- 图上的状态


def _branch_graph() -> GraphState:
    """start → check ─yes→ a → join；check ─else→ b → join；join 是汇合。"""
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _if_else("check", "yes"),
            _template("a"),
            _template("b"),
            _template("join"),
            _template("after"),
        ],
        [
            ("start", "check"),
            ("check", "yes", "a"),
            ("check", "else", "b"),
            ("a", "join"),
            ("b", "join"),
            ("join", "after"),
        ],
    )
    return GraphState(compile_plan(graph))


def test_only_the_start_node_is_a_root() -> None:
    state = _branch_graph()
    assert state.roots() == ["start"]
    assert state.status("start") is NodeState.READY
    assert state.status("check") is NodeState.PENDING


def test_unchosen_branch_is_skipped_and_the_join_still_runs() -> None:
    state = _branch_graph()
    state.roots()
    state.mark_running("start")
    assert state.complete("start", ("out",)) == (["check"], [])
    state.mark_running("check")
    ready, skipped = state.complete("check", ("yes",))
    assert (ready, skipped) == (["a"], ["b"])
    assert state.status("b") is NodeState.SKIPPED
    state.mark_running("a")
    assert state.complete("a", ("out",)) == (["join"], [])


def test_join_waits_for_every_incoming_edge() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, _template("a"), _template("b"), _template("join")],
        [("start", "a"), ("start", "b"), ("a", "join"), ("b", "join")],
    )
    state = GraphState(compile_plan(graph))
    state.roots()
    assert state.complete("start", ("out",)) == (["a", "b"], [])
    assert state.complete("a", ("out",)) == ([], [])
    assert state.status("join") is NodeState.PENDING
    assert state.complete("b", ("out",)) == (["join"], [])


def test_skips_propagate_until_a_live_edge() -> None:
    state = _branch_graph()
    state.roots()
    state.complete("start", ("out",))
    # 两个出口都没选：两条分支连同汇合和它后面的全部跳过
    ready, skipped = state.complete("check", ())
    assert ready == []
    assert skipped == ["a", "b", "join", "after"]
    # 第 0 条是 start → check，其余五条都断了
    assert [state.edge(i) for i in range(6)] == [EdgeState.LIVE] + [EdgeState.DEAD] * 5


def test_finished_nodes_are_not_revisited() -> None:
    state = _branch_graph()
    state.roots()
    state.complete("start", ("out",))
    state.complete("check", ("else",))
    assert state.status("a") is NodeState.SKIPPED
    state.complete("b", ("out",))
    assert state.status("join") is NodeState.READY
    assert state.complete("b", ("out",)) == ([], [])


# ---------------------------------------------------------------- 提前开始的回复节点


def _stream_graph(prefix: str = "") -> GraphState:
    """start → llm → ans；start → t → ans。ans 转发 llm.text。"""
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "llm", "type": "llm"},
            _template("t"),
            _answer("ans", prefix + "{{#llm.text#}}"),
        ],
        [("start", "llm"), ("start", "t"), ("llm", "ans"), ("t", "ans")],
    )
    return GraphState(compile_plan(graph))


def test_answer_starts_early_when_only_the_source_is_open() -> None:
    state = _stream_graph()
    state.roots()
    state.complete("start", ("out",))
    state.mark_running("llm")
    assert state.early_answers() == []  # t 的线还没定
    state.mark_running("t")
    state.complete("t", ("out",))
    assert state.early_answers() == [("ans", "llm")]
    state.mark_running("ans")
    assert state.early_answers() == []
    assert state.complete("llm", ("out",)) == ([], [])


def test_answer_does_not_start_before_the_source_runs() -> None:
    state = _stream_graph()
    state.roots()
    state.complete("start", ("out",))
    state.complete("t", ("out",))
    assert state.status("llm") is NodeState.READY
    assert state.early_answers() == []


def test_answer_waits_for_variables_before_the_source_text() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            {"id": "llm", "type": "llm"},
            _template("t"),
            _answer("ans", "{{#t.output#}}{{#sys.user_name#}}{{#llm.text#}}"),
        ],
        [("start", "llm"), ("start", "t"), ("llm", "ans"), ("t", "ans")],
    )
    state = GraphState(compile_plan(graph))
    state.roots()
    state.complete("start", ("out",))
    state.mark_running("llm")
    state.mark_running("t")
    assert state.early_answers() == []
    state.complete("t", ("out",))
    assert state.early_answers() == [("ans", "llm")]


def test_answer_that_streams_its_only_input_starts_with_the_source() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [START, {"id": "llm", "type": "llm"}, _answer("ans", "前缀{{#llm.text#}}")],
        [("start", "llm"), ("llm", "ans")],
    )
    state = GraphState(compile_plan(graph))
    state.roots()
    state.complete("start", ("out",))
    state.mark_running("llm")
    assert state.early_answers() == [("ans", "llm")]


# ---------------------------------------------------------------- 容器（M2.4，第 28.5 节）


def _iteration_graph() -> Any:
    iteration = {
        "id": "iter",
        "type": "iteration",
        "config": {"items": {"ref": ["start", "items"]}, "output": {"ref": ["b", "output"]}},
    }
    return graph_of(
        AgentKind.TASK,
        [
            START,
            iteration,
            {
                **_template("a", "{{#iter.item#}}{{#start.query#}}{{#sys.user_id#}}"),
                "parent_id": "iter",
            },
            {**_template("b", "{{#a.output#}}{{#iter.index#}}"), "parent_id": "iter"},
            {"id": "end", "type": "end"},
        ],
        [("start", "iter"), ("iter", "body", "a"), ("a", "b"), ("iter", "out", "end")],
    )


def test_container_bodies_are_compiled_with_the_main_graph() -> None:
    plan = compile_plan(_iteration_graph())
    # 主图里没有容器内的节点，跨作用域的 body 连线两边都不进
    assert set(plan.nodes) == {"start", "iter", "end"}
    assert [(e.source, e.handle, e.target) for e in plan.edges] == [
        ("start", "out", "iter"),
        ("iter", "out", "end"),
    ]
    body = plan.bodies["iter"]
    assert body.scope == "iter"
    assert set(body.nodes) == {"a", "b"}
    assert [(e.source, e.target) for e in body.edges] == [("a", "b")]
    assert body.bodies == {}
    assert body.conversation == ()
    # 内部计划的起点是 body 连向的节点
    assert GraphState(body).roots() == ["a"]
    assert compile_plan(_iteration_graph(), scope="iter").nodes.keys() == body.nodes.keys()


def test_body_refs_are_the_values_taken_after_each_round() -> None:
    plan = compile_plan(_iteration_graph())
    assert body_refs(plan.nodes["iter"].node) == (("b", "output"),)
    assert body_refs(plan.nodes["start"].node) == ()


def test_single_node_plan_of_a_container_keeps_its_body() -> None:
    plan = single_node_plan(_iteration_graph(), "iter")
    assert plan.partial
    assert set(plan.nodes) == {"iter"}
    assert plan.edges == ()
    assert set(plan.bodies["iter"].nodes) == {"a", "b"}
    assert len(plan.bodies["iter"].edges) == 1
    # 要从容器外取的：容器自己的、内部节点的、每轮取值的，去掉内部节点和容器变量
    assert outer_refs(plan, "iter") == (("start", "items"), ("start", "query"), ("sys", "user_id"))
    # 容器内的节点不能单独试
    with pytest.raises(PlanError):
        single_node_plan(_iteration_graph(), "a")


def test_outer_refs_of_a_plain_node_are_its_inputs() -> None:
    plan = compile_plan(_iteration_graph())
    assert outer_refs(plan, "start") == plan.inputs["start"]
    assert outer_refs(plan.bodies["iter"], "a") == plan.bodies["iter"].inputs["a"]
