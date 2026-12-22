import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../docs/api/openapi.json?raw';
import { FIELD_LABEL_MAX_LENGTH, FIELD_NAME_MAX_LENGTH, FIELD_OPTIONS_MAX } from './fieldDecl';
import {
  AGENT_LIMIT_SPECS,
  FALLBACK_MODELS_MAX,
  FIELD_DECL_MAX,
  HISTORY_TURNS_MAX,
  KB_IDS_MAX,
  NO_HIT_TEXT_MAX_LENGTH,
  REASONING_EFFORTS,
  TEMPERATURE,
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

describe('control bounds match the DSL schema', () => {
  it('agent limits: maximum and default', () => {
    for (const spec of AGENT_LIMIT_SPECS) {
      const schema = property('AgentLimits', spec.key);
      expect([spec.key, spec.max, spec.fallback]).toEqual([
        spec.key,
        schema.maximum,
        schema.default,
      ]);
    }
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
});
