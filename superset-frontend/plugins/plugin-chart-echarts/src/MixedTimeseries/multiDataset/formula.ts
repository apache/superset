/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */

/**
 * Arithmetic over the two query results of a multi-dataset Mixed Timeseries
 * chart. The grammar is fixed: the identifiers `A` and `B`, non-negative
 * numeric literals, `+ - * /`, parentheses and unary minus. The expression
 * is parsed by a small recursive-descent parser and evaluated over the AST.
 * Nothing is passed to `eval` or `Function`.
 */

export type FormulaNode =
  | { kind: 'number'; value: number }
  | { kind: 'variable'; name: 'A' | 'B' }
  | { kind: 'negate'; operand: FormulaNode }
  | {
      kind: 'binary';
      operator: '+' | '-' | '*' | '/';
      left: FormulaNode;
      right: FormulaNode;
    };

export class FormulaSyntaxError extends Error {
  readonly position: number;

  constructor(message: string, position: number) {
    super(message);
    this.name = 'FormulaSyntaxError';
    this.position = position;
  }
}

type Token =
  | { kind: 'number'; value: number; position: number }
  | { kind: 'variable'; name: 'A' | 'B'; position: number }
  | { kind: 'operator'; value: '+' | '-' | '*' | '/'; position: number }
  | { kind: 'open' | 'close' | 'end'; position: number };

const NUMBER_PATTERN = /^(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?/;

function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  let index = 0;
  while (index < source.length) {
    const char = source[index];
    if (/\s/.test(char)) {
      index += 1;
    } else if (char === 'A' || char === 'B') {
      tokens.push({ kind: 'variable', name: char, position: index });
      index += 1;
    } else if (char === '+' || char === '-' || char === '*' || char === '/') {
      tokens.push({ kind: 'operator', value: char, position: index });
      index += 1;
    } else if (char === '(') {
      tokens.push({ kind: 'open', position: index });
      index += 1;
    } else if (char === ')') {
      tokens.push({ kind: 'close', position: index });
      index += 1;
    } else {
      const match = NUMBER_PATTERN.exec(source.slice(index));
      if (!match) {
        throw new FormulaSyntaxError(`Unexpected character "${char}"`, index);
      }
      tokens.push({
        kind: 'number',
        value: Number(match[0]),
        position: index,
      });
      index += match[0].length;
    }
  }
  tokens.push({ kind: 'end', position: source.length });
  return tokens;
}

function describe(token: Token): string {
  switch (token.kind) {
    case 'number':
      return String(token.value);
    case 'variable':
      return token.name;
    case 'operator':
      return token.value;
    case 'open':
      return '(';
    case 'close':
      return ')';
    default:
      return '';
  }
}

class FormulaParser {
  private readonly tokens: Token[];

  private cursor = 0;

  constructor(tokens: Token[]) {
    this.tokens = tokens;
  }

  parse(): FormulaNode {
    const ast = this.parseExpression();
    const trailing = this.peek();
    if (trailing.kind !== 'end') this.fail(trailing);
    return ast;
  }

  private peek(): Token {
    return this.tokens[this.cursor];
  }

  private advance(): Token {
    const token = this.tokens[this.cursor];
    this.cursor += 1;
    return token;
  }

  private fail(token: Token): never {
    const found =
      token.kind === 'end' ? 'end of formula' : `"${describe(token)}"`;
    throw new FormulaSyntaxError(`Unexpected ${found}`, token.position);
  }

  // expression := term (('+' | '-') term)*
  private parseExpression(): FormulaNode {
    let node = this.parseTerm();
    for (
      let token = this.peek();
      token.kind === 'operator' && (token.value === '+' || token.value === '-');
      token = this.peek()
    ) {
      this.advance();
      node = {
        kind: 'binary',
        operator: token.value,
        left: node,
        right: this.parseTerm(),
      };
    }
    return node;
  }

  // term := unary (('*' | '/') unary)*
  private parseTerm(): FormulaNode {
    let node = this.parseUnary();
    for (
      let token = this.peek();
      token.kind === 'operator' && (token.value === '*' || token.value === '/');
      token = this.peek()
    ) {
      this.advance();
      node = {
        kind: 'binary',
        operator: token.value,
        left: node,
        right: this.parseUnary(),
      };
    }
    return node;
  }

  // unary := '-' unary | primary
  private parseUnary(): FormulaNode {
    const token = this.peek();
    if (token.kind === 'operator' && token.value === '-') {
      this.advance();
      return { kind: 'negate', operand: this.parseUnary() };
    }
    return this.parsePrimary();
  }

  // primary := number | 'A' | 'B' | '(' expression ')'
  private parsePrimary(): FormulaNode {
    const token = this.advance();
    if (token.kind === 'number') return { kind: 'number', value: token.value };
    if (token.kind === 'variable') {
      return { kind: 'variable', name: token.name };
    }
    if (token.kind === 'open') {
      const inner = this.parseExpression();
      const closing = this.advance();
      if (closing.kind !== 'close') this.fail(closing);
      return inner;
    }
    return this.fail(token);
  }
}

/**
 * Parses a formula into an AST.
 *
 * @throws FormulaSyntaxError when the text is not in the grammar
 */
export function parseFormula(source: string): FormulaNode {
  return new FormulaParser(tokenize(source)).parse();
}

function evaluate(
  node: FormulaNode,
  values: { A: number | null; B: number | null },
): number | null {
  switch (node.kind) {
    case 'number':
      return node.value;
    case 'variable':
      return values[node.name];
    case 'negate': {
      const operand = evaluate(node.operand, values);
      return operand === null ? null : -operand;
    }
    default: {
      const left = evaluate(node.left, values);
      const right = evaluate(node.right, values);
      if (left === null || right === null) return null;
      switch (node.operator) {
        case '+':
          return left + right;
        case '-':
          return left - right;
        case '*':
          return left * right;
        default:
          return right === 0 ? null : left / right;
      }
    }
  }
}

/**
 * Evaluates a parsed formula for one bucket.
 *
 * Returns `null` when either input is `null`, when a division has a zero
 * divisor, or when the result is not a finite number. A null result is a gap
 * in the line; it is never bridged or set to zero.
 */
export function evaluateFormula(
  node: FormulaNode,
  values: { A: number | null; B: number | null },
): number | null {
  const result = evaluate(node, values);
  return result !== null && Number.isFinite(result) ? result : null;
}
