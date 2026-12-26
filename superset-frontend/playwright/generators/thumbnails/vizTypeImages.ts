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
 * Works out where each viz type's picker images live by reading the source:
 * the preset that registers the plugins (`new XPlugin().configure({ key })`),
 * the file that declares each plugin class, and the `thumbnail`,
 * `thumbnailDark` and `exampleGallery` entries of that plugin's metadata.
 * The capture tool writes to these paths, so a plugin that adds or renames
 * an image needs no change here.
 */
import fs from 'fs';
import path from 'path';
// eslint-disable-next-line import/no-extraneous-dependencies
import { parseSync } from '@babel/core';

export interface GalleryImage {
  url: string;
  urlDark?: string;
}

export interface VizTypeImages {
  vizType: string;
  /** The file declaring the plugin class, relative to superset-frontend. */
  pluginFile: string;
  thumbnail?: string;
  thumbnailDark?: string;
  gallery: GalleryImage[];
}

const MAIN_PRESET = 'src/visualizations/presets/MainPreset.ts';
const VIZ_TYPE_ENUM = 'packages/superset-ui-core/src/chart/types/VizType.ts';
const EXTENSIONS = ['.ts', '.tsx', '/index.ts', '/index.tsx'];

/** Aliases from tsconfig.json `paths` that plugin imports go through. */
const PATH_ALIASES: [RegExp, string][] = [
  [/^@superset-ui\/core$/, 'packages/superset-ui-core/src'],
  [/^@superset-ui\/(plugin-chart-[^/]+)$/, 'plugins/$1/src'],
  [/^@superset-ui\/(preset-chart-[^/]+)$/, 'plugins/$1/src'],
  [/^src\/(.*)$/, 'src/$1'],
];

// Babel AST nodes are walked generically; only the fields read here are typed.
interface AstNode {
  type: string;
  [key: string]: unknown;
}

interface ImportBinding {
  source: string;
  imported: string; // 'default' for default imports
}

interface ParsedFile {
  file: string;
  program: AstNode;
  imports: Map<string, ImportBinding>;
}

const isNode = (value: unknown): value is AstNode =>
  !!value && typeof value === 'object' && 'type' in value;

function walk(node: unknown, visit: (node: AstNode) => void): void {
  if (Array.isArray(node)) {
    node.forEach(child => walk(child, visit));
    return;
  }
  if (!isNode(node)) return;
  visit(node);
  Object.entries(node).forEach(([key, value]) => {
    if (!['loc', 'start', 'end', 'extra', 'comments'].includes(key)) {
      walk(value, visit);
    }
  });
}

const nameOf = (node: unknown): string | undefined => {
  if (!isNode(node)) return undefined;
  if (node.type === 'Identifier') return node.name as string;
  if (node.type === 'StringLiteral') return node.value as string;
  return undefined;
};

export function collectVizTypeImages(
  frontendRoot: string,
): Map<string, VizTypeImages> {
  const cache = new Map<string, ParsedFile>();

  const parse = (file: string): ParsedFile => {
    const cached = cache.get(file);
    if (cached) return cached;
    const ast = parseSync(fs.readFileSync(file, 'utf8'), {
      filename: file,
      babelrc: false,
      configFile: false,
      parserOpts: { plugins: ['typescript', 'jsx'] },
    }) as unknown as { program: AstNode };
    const imports = new Map<string, ImportBinding>();
    (ast.program.body as AstNode[]).forEach(statement => {
      if (statement.type !== 'ImportDeclaration') return;
      const source = (statement.source as AstNode).value as string;
      (statement.specifiers as AstNode[]).forEach(specifier => {
        const local = nameOf(specifier.local)!;
        if (specifier.type === 'ImportDefaultSpecifier') {
          imports.set(local, { source, imported: 'default' });
        } else if (specifier.type === 'ImportSpecifier') {
          imports.set(local, { source, imported: nameOf(specifier.imported)! });
        }
      });
    });
    const parsed = { file, program: ast.program, imports };
    cache.set(file, parsed);
    return parsed;
  };

  /** Resolves an import specifier to a file, following tsconfig aliases. */
  const resolveModule = (source: string, fromFile: string): string => {
    let base: string | undefined;
    if (source.startsWith('.')) {
      base = path.resolve(path.dirname(fromFile), source);
    } else {
      const alias = PATH_ALIASES.find(([pattern]) => pattern.test(source));
      if (alias) {
        base = path.join(frontendRoot, source.replace(alias[0], alias[1]));
      }
    }
    if (!base) {
      throw new Error(`Cannot resolve "${source}" from ${fromFile}`);
    }
    if (/\.[a-z]+$/i.test(source) && fs.existsSync(base)) return base;
    const match = EXTENSIONS.map(ext => base + ext).find(fs.existsSync);
    if (!match) throw new Error(`Cannot resolve "${source}" from ${fromFile}`);
    return match;
  };

  /** Finds the file that declares `exportName` as exported by `file`. */
  const findDeclaration = (
    file: string,
    exportName: string,
    seen = new Set<string>(),
  ): string | undefined => {
    const key = `${file}#${exportName}`;
    if (seen.has(key)) return undefined;
    seen.add(key);
    const { program, imports } = parse(file);
    const followLocal = (local: string): string | undefined => {
      const binding = imports.get(local);
      return binding
        ? findDeclaration(
            resolveModule(binding.source, file),
            binding.imported,
            seen,
          )
        : file; // declared in this file
    };
    for (const statement of program.body as AstNode[]) {
      if (statement.type === 'ExportDefaultDeclaration') {
        if (exportName !== 'default') continue;
        const declaration = statement.declaration as AstNode;
        return declaration.type === 'Identifier'
          ? followLocal(nameOf(declaration)!)
          : file;
      }
      if (statement.type === 'ExportNamedDeclaration') {
        const declaration = statement.declaration as AstNode | null;
        if (declaration && nameOf(declaration.id) === exportName) return file;
        for (const specifier of (statement.specifiers as AstNode[]) ?? []) {
          if (nameOf(specifier.exported) !== exportName) continue;
          const local = nameOf(specifier.local)!;
          const source = (statement.source as AstNode | null)?.value as
            | string
            | undefined;
          return source
            ? findDeclaration(resolveModule(source, file), local, seen)
            : followLocal(local);
        }
      }
      if (statement.type === 'ExportAllDeclaration') {
        const source = (statement.source as AstNode).value as string;
        const found = findDeclaration(
          resolveModule(source, file),
          exportName,
          seen,
        );
        if (found) return found;
      }
    }
    return undefined;
  };

  const vizTypeValues = new Map<string, string>();
  walk(parse(path.join(frontendRoot, VIZ_TYPE_ENUM)).program, node => {
    if (node.type === 'TSEnumMember' && isNode(node.initializer)) {
      vizTypeValues.set(
        nameOf(node.id)!,
        (node.initializer as AstNode).value as string,
      );
    }
  });

  const keyOf = (node: AstNode): string | undefined => {
    if (node.type === 'StringLiteral') return node.value as string;
    if (node.type === 'MemberExpression' && nameOf(node.object) === 'VizType') {
      return vizTypeValues.get(nameOf(node.property)!);
    }
    return undefined;
  };

  const resolveIdentifier = (file: ParsedFile, local: unknown) => {
    const name = nameOf(local);
    const binding = name ? file.imports.get(name) : undefined;
    if (!binding) return undefined;
    const { source } = binding;
    // Package imports (not relative, no tsconfig alias) aren't plugin images.
    if (
      !source.startsWith('.') &&
      !PATH_ALIASES.some(([pattern]) => pattern.test(source))
    ) {
      return undefined;
    }
    return path.relative(frontendRoot, resolveModule(source, file.file));
  };

  /** Reads thumbnail/thumbnailDark/exampleGallery from a plugin's metadata. */
  const readImages = (vizType: string, pluginFile: string): VizTypeImages => {
    const parsed = parse(pluginFile);
    const result: VizTypeImages = {
      vizType,
      pluginFile: path.relative(frontendRoot, pluginFile),
      gallery: [],
    };
    walk(parsed.program, node => {
      if (node.type !== 'ObjectExpression') return;
      const props = new Map<string, AstNode>();
      (node.properties as AstNode[]).forEach(prop => {
        if (prop.type === 'ObjectProperty') {
          props.set(nameOf(prop.key)!, prop.value as AstNode);
        }
      });
      if (!props.has('thumbnail')) return;
      result.thumbnail = resolveIdentifier(parsed, props.get('thumbnail'));
      result.thumbnailDark = resolveIdentifier(
        parsed,
        props.get('thumbnailDark'),
      );
      const gallery = props.get('exampleGallery');
      if (gallery?.type === 'ArrayExpression') {
        (gallery.elements as AstNode[]).forEach(element => {
          if (element?.type !== 'ObjectExpression') return;
          const item: Partial<GalleryImage> = {};
          (element.properties as AstNode[]).forEach(prop => {
            const key = nameOf(prop.key);
            if (key === 'url' || key === 'urlDark') {
              item[key] = resolveIdentifier(parsed, prop.value);
            }
          });
          if (item.url) {
            result.gallery.push({
              url: item.url,
              ...(item.urlDark ? { urlDark: item.urlDark } : {}),
            });
          }
        });
      }
    });
    if (!result.thumbnailDark) delete result.thumbnailDark;
    return result;
  };

  const images = new Map<string, VizTypeImages>();
  const visitPreset = (presetFile: string) => {
    const parsed = parse(presetFile);
    walk(parsed.program, node => {
      if (node.type !== 'NewExpression') return;
      const className = nameOf(node.callee);
      const binding = className ? parsed.imports.get(className) : undefined;
      if (!binding) return;
      const declaration = findDeclaration(
        resolveModule(binding.source, presetFile),
        binding.imported,
      );
      if (!declaration) return;
      if (className!.endsWith('Preset')) {
        visitPreset(declaration);
      }
    });
    walk(parsed.program, node => {
      // new SomePlugin().configure({ key: ... })
      if (
        node.type !== 'CallExpression' ||
        !isNode(node.callee) ||
        node.callee.type !== 'MemberExpression' ||
        nameOf(node.callee.property) !== 'configure'
      ) {
        return;
      }
      const target = node.callee.object as AstNode;
      const [options] = node.arguments as AstNode[];
      if (
        target.type !== 'NewExpression' ||
        options?.type !== 'ObjectExpression'
      )
        return;
      const keyProp = (options.properties as AstNode[]).find(
        prop => nameOf(prop.key) === 'key',
      );
      const vizType = keyProp && keyOf(keyProp.value as AstNode);
      const binding = parsed.imports.get(nameOf(target.callee)!);
      if (!vizType || !binding) return;
      const declaration = findDeclaration(
        resolveModule(binding.source, presetFile),
        binding.imported,
      );
      if (!declaration) return;
      const entry = readImages(vizType, declaration);
      if (entry.thumbnail || entry.gallery.length) images.set(vizType, entry);
    });
  };

  visitPreset(path.join(frontendRoot, MAIN_PRESET));
  return images;
}
