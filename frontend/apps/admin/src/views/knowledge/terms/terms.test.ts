import { describe, expect, it } from 'vitest';
import { splitTerms } from './terms';

describe('splitTerms', () => {
  it('splits on line breaks, commas and enumeration commas', () => {
    expect(splitTerms('混合检索\r\n向量数据库,RRF，重排、分词\n')).toEqual([
      '混合检索',
      '向量数据库',
      'RRF',
      '重排',
      '分词',
    ]);
  });

  it('drops blank items and surrounding spaces', () => {
    expect(splitTerms('  RAG  \n\n , ，、\t\n 知识库 ')).toEqual(['RAG', '知识库']);
    expect(splitTerms('')).toEqual([]);
    expect(splitTerms(' \n , ')).toEqual([]);
  });

  it('removes duplicates the way the backend folds terms, keeping the first spelling', () => {
    expect(splitTerms('RAG\nrag、ＲＡＧ\nvector  db,Vector db')).toEqual(['RAG', 'vector  db']);
  });
});
