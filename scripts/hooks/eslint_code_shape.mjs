/**
 * 前端代码形状规则（与 scripts/hooks/check_code_shape.py 的后端规则口径一致）：
 * 循环嵌套、查询函数写副作用、文件与函数体量、魔法数字。
 * frontend/ 与 store/web/ 的 eslint.config.mjs 都从这里引入，只维护这一份。
 */

const LOOP = ':matches(ForStatement, ForInStatement, ForOfStatement, WhileStatement, DoWhileStatement)';
const QUERY_NAME = '/^(get|list|find|fetch|load|select|is|has|count|check|query|search)[A-Z]/';
const WRITE_METHOD = '/^(post|put|patch|delete|setItem|removeItem|clear)$/';
const QUERY_FUNCTION = [
  `FunctionDeclaration[id.name=${QUERY_NAME}]`,
  `VariableDeclarator[id.name=${QUERY_NAME}] > :function`,
  `MethodDefinition[key.name=${QUERY_NAME}] > FunctionExpression`,
  `Property[key.name=${QUERY_NAME}] > :function`,
].join(', ');

const structureRules = {
  'max-depth': ['error', 4],
  complexity: ['error', 10],
  'max-lines': ['error', { max: 400, skipBlankLines: true, skipComments: true }],
  'max-lines-per-function': ['error', { max: 60, skipBlankLines: true, skipComments: true, IIFEs: true }],
  'max-statements': ['error', 30],
  'max-params': ['error', 4],
  'max-nested-callbacks': ['error', 3],
  'no-restricted-syntax': [
    'error',
    { selector: `${LOOP} ${LOOP} ${LOOP}`, message: '循环嵌套不能超过 2 层' },
    {
      selector: `:matches(${QUERY_FUNCTION}) CallExpression[callee.property.name=${WRITE_METHOD}]`,
      message: '查询函数（get/list/is/has…）里不能有写操作',
    },
  ],
};

const magicNumberRules = {
  'no-magic-numbers': 'off',
  '@typescript-eslint/no-magic-numbers': [
    'error',
    {
      ignore: [-1, 0, 1, 2],
      ignoreDefaultValues: true,
      ignoreClassFieldInitialValues: true,
      ignoreEnums: true,
      ignoreNumericLiteralTypes: true,
      ignoreReadonlyClassProperties: true,
      ignoreTypeIndexes: true,
      detectObjects: true,
    },
  ],
};

const testRelaxations = {
  '@typescript-eslint/no-magic-numbers': 'off',
  'max-lines-per-function': 'off',
  'max-statements': 'off',
  'max-nested-callbacks': ['error', 4],
};

/**
 * @param {{ sourceGlobs: string[] }} options sourceGlobs：业务源码范围，魔法数字只在这里检查
 */
export function codeShapeConfigs({ sourceGlobs }) {
  return [
    {
      files: ['**/*.{ts,tsx,mts,cts,vue}'],
      ignores: ['**/*.d.ts'],
      rules: structureRules,
    },
    {
      files: sourceGlobs,
      ignores: ['**/*.d.ts'],
      rules: magicNumberRules,
    },
    {
      files: ['**/*.{test,spec}.{ts,tsx}'],
      rules: testRelaxations,
    },
  ];
}
