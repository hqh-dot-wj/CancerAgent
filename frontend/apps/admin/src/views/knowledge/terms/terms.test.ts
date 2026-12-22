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

  it('keeps inline synonym assignment lines intact instead of splitting synonyms on commas', () => {
    expect(splitTerms('红冲 = 费用冲销, 红字冲销\n向量数据库, RRF\n红冲＝重复主词')).toEqual([
      '红冲 = 费用冲销, 红字冲销',
      '向量数据库',
      'RRF',
    ]);
  });

  it('treats the full-width equals sign as an assignment, like the backend', () => {
    expect(splitTerms('红冲＝费用冲销，红字冲销\n冲销')).toEqual([
      '红冲＝费用冲销，红字冲销',
      '冲销',
    ]);
    expect(splitTerms('红冲 = 费用冲销\n红冲＝红字冲销')).toEqual(['红冲 = 费用冲销']);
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
