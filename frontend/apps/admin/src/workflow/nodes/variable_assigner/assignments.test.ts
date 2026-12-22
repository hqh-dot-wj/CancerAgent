import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { chainGraph } from '@/workflow/controls/nodeTesting';
import type { ConversationVariable, Graph } from '@/workflow/dsl/types';
import {
  ASSIGNMENTS_MAX,
  type Assignment,
  assignOpChoices,
  assignValueType,
  conversationVariables,
  newAssignment,
  variableType,
  withAssignOp,
  withVariable,
} from './assignments';

const schemas = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, { maxItems?: number }> }> };
  }
).components.schemas;

const VARIABLES: ConversationVariable[] = [
  { name: 'tags', type: 'array[string]', default: null },
  { name: 'count', type: 'number', default: null },
  { name: '', type: 'string', default: null },
];

function withVariables(kind: Graph['kind']): Graph {
  return { ...chainGraph(kind, []), conversation_variables: VARIABLES };
}

function assignment(extra: Partial<Assignment>): Assignment {
  return { ...newAssignment(), ...extra };
}

describe('variable assignments', () => {
  it('caps the items like the DSL schema and starts a row as an empty set', () => {
    expect(ASSIGNMENTS_MAX).toBe(schemas.VariableAssignerConfig?.properties.items?.maxItems);
    expect(newAssignment()).toEqual({ variable: null, op: 'set', value: null });
  });

  it('lists the named conversation variables of chat agents only', () => {
    expect(conversationVariables(withVariables('chat')).map((item) => item.name)).toEqual([
      'tags',
      'count',
    ]);
    expect(conversationVariables(withVariables('task'))).toEqual([]);
    expect(variableType(VARIABLES, 'count')).toBe('number');
    expect(variableType(VARIABLES, 'gone')).toBeNull();
    expect(variableType(VARIABLES, null)).toBeNull();
  });

  it('offers append only for arrays, keeping one already chosen', () => {
    expect(assignOpChoices('array[string]', 'set')).toEqual(['set', 'append', 'clear']);
    expect(assignOpChoices('number', 'set')).toEqual(['set', 'clear']);
    expect(assignOpChoices('number', 'append')).toEqual(['set', 'append', 'clear']);
    expect(assignOpChoices(null, 'set')).toEqual(['set', 'clear']);
  });

  it('expects the variable type when setting and the element type when appending', () => {
    expect(assignValueType('set', 'array[number]')).toBe('array[number]');
    expect(assignValueType('append', 'array[number]')).toBe('number');
    expect(assignValueType('clear', 'number')).toBeNull();
    expect(assignValueType('set', null)).toBeNull();
  });

  it('a new variable keeps a value of the same type and drops one of another', () => {
    const count = assignment({ variable: 'count', value: { value: 3 } });
    expect(withVariable(count, 'total', 'number', 'number')).toEqual({
      ...count,
      variable: 'total',
    });
    expect(withVariable(count, 'tags', 'number', 'array[string]')).toEqual({
      variable: 'tags',
      op: 'set',
      value: null,
    });
    const fresh = assignment({ value: { value: 'a' } });
    expect(withVariable(fresh, 'name', null, 'string')).toEqual({ ...fresh, variable: 'name' });
  });

  it('appending to a variable that is not an array becomes a set', () => {
    const append = assignment({ variable: 'tags', op: 'append', value: { value: 'a' } });
    expect(withVariable(append, 'name', 'array[string]', 'string')).toEqual({
      variable: 'name',
      op: 'set',
      value: { value: 'a' },
    });
    expect(withVariable(append, 'gone', 'array[string]', null).op).toBe('append');
  });

  it('a new operation keeps a value of the same type; clear drops it', () => {
    const set = assignment({ variable: 'tags', value: { value: ['a'] } });
    expect(withAssignOp(set, 'append', 'array[string]')).toEqual({
      ...set,
      op: 'append',
      value: null,
    });
    expect(withAssignOp(set, 'clear', 'array[string]')).toEqual({
      ...set,
      op: 'clear',
      value: null,
    });
    const unknown = assignment({ variable: 'gone', value: { value: 1 } });
    expect(withAssignOp(unknown, 'append', null).value).toEqual({ value: 1 });
  });
});
