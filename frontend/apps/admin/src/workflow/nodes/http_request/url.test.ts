import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import {
  checkTarget,
  HTTP_TARGET_URL_MAX_LENGTH,
  placeholderInAuthority,
  staticPrefix,
  urlHost,
} from './url';

interface SchemaProps {
  properties: Record<string, { maxLength?: number }>;
}
const schemas = (
  JSON.parse(openapiText) as { components: { schemas: Record<string, SchemaProps> } }
).components.schemas;

const REF = '{{#start.path#}}';

describe('http request url', () => {
  it('the static prefix stops at the first placeholder', () => {
    expect(staticPrefix(`https://api.example.com/orders/${REF}?q=1`)).toBe(
      'https://api.example.com/orders/',
    );
    expect(staticPrefix('https://api.example.com/orders')).toBe('https://api.example.com/orders');
  });

  it.each([
    [`https://${REF}/orders`, true],
    [`${REF}`, true],
    [`https://api.example.com${REF}`, true],
    [`https://api.example.com:${REF}/orders`, true],
    [`https://api.example.com/${REF}`, false],
    [`https://api.example.com?q=${REF}`, false],
    [`https://api.example.com:8443/v1/${REF}`, false],
    ['https://api.example.com', false],
    ['', false],
  ])('%s has a placeholder in the authority: %s', (url, expected) => {
    expect(placeholderInAuthority(url)).toBe(expected);
  });

  it('the card host keeps the port and drops the user info', () => {
    expect(urlHost(`https://api.example.com:8443/v1/${REF}`)).toBe('api.example.com:8443');
    expect(urlHost('https://user:pw@api.example.com/v1')).toBe('api.example.com');
    expect(urlHost(`https://${REF}/v1`)).toBe('');
    expect(urlHost('')).toBe('');
  });

  it('sends the template as written, without the outer blanks', () => {
    const templated = `https://api.example.com/orders/${REF}`;
    expect(checkTarget(templated)).toBe(templated);
    expect(checkTarget('https://api.example.com/orders  ')).toBe('https://api.example.com/orders');
    expect(checkTarget('')).toBeNull();
    expect(checkTarget(`https://${REF}/orders`)).toBeNull();
    const long = `https://api.example.com/${REF}${'a'.repeat(HTTP_TARGET_URL_MAX_LENGTH)}`;
    expect(checkTarget(long)).toBeNull();
  });

  it('the target length matches the check request schema', () => {
    expect(schemas.HttpTargetCheckIn?.properties.url?.maxLength).toBe(HTTP_TARGET_URL_MAX_LENGTH);
  });
});
