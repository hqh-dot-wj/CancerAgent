import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../docs/api/openapi.json?raw';
import { FIELD_LABEL_MAX_LENGTH, FIELD_NAME_MAX_LENGTH, FIELD_OPTIONS_MAX } from './fieldDecl';
import { SKILL_BINDING_IDS_MAX } from '@/views/agents/bindings/bindingKinds';
import {
  AGENT_LIMIT_SPECS,
  type AgentLimitSpec,
  END_OUTPUTS_MAX,
  FALLBACK_MODELS_MAX,
  FIELD_DECL_MAX,
  HISTORY_TURNS_MAX,
  KB_IDS_MAX,
  NO_HIT_TEXT_MAX_LENGTH,
  OUTPUT_TOKENS,
  REASONING_EFFORTS,
  SKILL_INSTRUCTION_MAX_LENGTH,
  SKILL_LIMIT_SPECS,
  TEMPERATURE,
  TEMPLATE_MAX_LENGTH,
  TOP_P,
} from './bounds';

/** 上限对照导出的接口契约（make gen-api 生成，CI 查漂移）：后端改了范围，这里先红 */

interface Property {
  maximum?: number;
  maxItems?: number;
  maxLength?: number;
  default?: unknown;
  enum?: unknown[];
  anyOf?: Property[];
}

const schemas = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, Property> }> };
  }
).components.schemas;

/** 可空字段的约束写在 anyOf 的非 null 分支里 */
function property(schema: string, name: string): Property {
  const found = schemas[schema]?.properties[name];
  if (!found) {
    throw new Error(`${schema}.${name} 不在 openapi.json 里`);
  }
  return found.anyOf?.find((item) => item.maximum !== undefined || item.enum) ?? found;
}

function expectLimits(schema: string, specs: readonly AgentLimitSpec[]): void {
  for (const spec of specs) {
    const { maximum, default: fallback } = property(schema, spec.key);
    expect([spec.key, spec.max, spec.fallback]).toEqual([spec.key, maximum, fallback]);
  }
}

describe('control bounds match the DSL schema', () => {
  it('agent and skill limits: maximum and default', () => {
    expectLimits('AgentLimits', AGENT_LIMIT_SPECS);
    expectLimits('SkillLimits', SKILL_LIMIT_SPECS);
  });

  it('model params', () => {
    expect(TEMPERATURE.max).toBe(property('ModelParams', 'temperature').maximum);
    expect(TOP_P.max).toBe(property('ModelParams', 'top_p').maximum);
    expect([...REASONING_EFFORTS]).toEqual(property('ModelParams', 'reasoning_effort').enum);
  });

  it('list sizes and text lengths', () => {
    expect(FALLBACK_MODELS_MAX).toBe(property('AgentConfig', 'fallback_models').maxItems);
    expect(HISTORY_TURNS_MAX).toBe(property('AgentConfig', 'history_turns').maximum);
    expect(KB_IDS_MAX).toBe(property('AgentKnowledge', 'kb_ids').maxItems);
    expect(NO_HIT_TEXT_MAX_LENGTH).toBe(property('NoHitFixedReply', 'text').maxLength);
    expect(FIELD_DECL_MAX).toBe(property('StartConfig', 'inputs').maxItems);
    expect(FIELD_NAME_MAX_LENGTH).toBe(property('FieldDecl', 'name').maxLength);
    expect(FIELD_LABEL_MAX_LENGTH).toBe(property('FieldDecl', 'label').maxLength);
    expect(FIELD_OPTIONS_MAX).toBe(property('FieldDecl', 'options').maxItems);
  });

  it('skills', () => {
    expect(SKILL_BINDING_IDS_MAX).toBe(property('AgentConfig', 'skill_binding_ids').maxItems);
    expect(SKILL_INSTRUCTION_MAX_LENGTH).toBe(property('SkillConfig', 'instruction').maxLength);
    expect(FIELD_DECL_MAX).toBe(property('SkillOutputSchema', 'fields').maxItems);
  });

  it('content nodes of the canvas', () => {
    const tokens = property('LlmConfig', 'max_output_tokens');
    expect([OUTPUT_TOKENS.max, OUTPUT_TOKENS.fallback]).toEqual([tokens.maximum, tokens.default]);
    expect(FALLBACK_MODELS_MAX).toBe(property('LlmConfig', 'fallback_models').maxItems);
    expect(HISTORY_TURNS_MAX).toBe(property('LlmConfig', 'history_turns').maximum);
    expect(FIELD_DECL_MAX).toBe(property('JsonResponseFormat', 'fields').maxItems);
    expect(KB_IDS_MAX).toBe(property('KnowledgeRetrievalConfig', 'kb_ids').maxItems);
    expect(END_OUTPUTS_MAX).toBe(property('EndConfig', 'outputs').maxItems);
    expect(FIELD_NAME_MAX_LENGTH).toBe(property('EndOutput', 'name').maxLength);
    const template = schemas.Template as unknown as Property;
    expect(TEMPLATE_MAX_LENGTH).toBe(template.maxLength);
  });
});
