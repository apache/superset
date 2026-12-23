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

/**
 * Module Federation build of the chat assistant, for `superset-extensions
 * build`/`bundle` (run from ../, where extension.json is). It follows the
 * CLI's template, with two differences: it compiles with the swc-loader
 * superset-frontend already has, and it maps the subpaths the host doesn't
 * share (`/theme`, `/translation`, emotion's JSX runtime) onto the host's
 * own namespaces (see src/shims/).
 *
 * `npm run dev` is the watch mode. `superset-extensions dev` only watches
 * frontend/, and the assistant's code lives in the package's src/, so this
 * watches that instead and writes straight into ../dist, the directory
 * LOCAL_EXTENSIONS serves, pointing ../dist/manifest.json at each new
 * remote entry. Run `superset-extensions build` once first for the manifest.
 */
import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';
import webpack from 'webpack';

const { ModuleFederationPlugin } = webpack.container;
const __dirname = path.dirname(fileURLToPath(import.meta.url));

const SHIMS = path.resolve(__dirname, 'src/shims');
const DIST = path.resolve(__dirname, '../dist');

/** After each watch rebuild, point the CLI-built manifest at the new entry. */
class UpdateManifestPlugin {
  apply(compiler) {
    compiler.hooks.done.tap('UpdateManifestPlugin', stats => {
      if (stats.hasErrors()) return;
      const manifestPath = path.join(DIST, 'manifest.json');
      if (!fs.existsSync(manifestPath)) {
        throw new Error(
          `${manifestPath} not found: run \`superset-extensions build\` in ` +
            `${path.dirname(DIST)} before \`npm run dev\`.`,
        );
      }
      const remoteEntry = Object.keys(stats.compilation.assets).find(name =>
        /^remoteEntry\..+\.js$/.test(name),
      );
      const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
      manifest.frontend = { ...manifest.frontend, remoteEntry };
      fs.writeFileSync(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
    });
  }
}

export default (env, argv) => {
  const watching = Boolean(argv.watch);
  return {
    mode: argv.mode || 'production',
    devtool: watching ? 'eval-source-map' : false,
    entry: {},
    output: {
      clean: true,
      chunkFilename: '[name].[contenthash].js',
      path: watching
        ? path.join(DIST, 'frontend/dist')
        : path.resolve(__dirname, 'dist'),
      // Chunks load from wherever the host loaded remoteEntry from. A
      // root-relative path here breaks every chunk request when Superset
      // is served under a subpath (e.g. `/analytics/`).
      publicPath: 'auto',
    },
    resolve: {
      extensions: ['.ts', '.tsx', '.js', '.jsx'],
      alias: {
        '@apache-superset/core/theme$': path.join(SHIMS, 'theme.ts'),
        '@apache-superset/core/translation$': path.join(
          SHIMS,
          'translation.ts',
        ),
        '@emotion/react/jsx-runtime$': path.join(SHIMS, 'jsxRuntime.ts'),
      },
    },
    module: {
      rules: [
        {
          test: /\.tsx?$/,
          exclude: /node_modules/,
          loader: 'swc-loader',
          options: {
            jsc: {
              parser: { syntax: 'typescript', tsx: true, dynamicImport: true },
              transform: {
                // Never the dev runtime (`jsxDEV`), which the shim lacks.
                react: {
                  runtime: 'automatic',
                  importSource: '@emotion/react',
                  development: false,
                },
              },
              target: 'es2015',
            },
          },
        },
      ],
    },
    plugins: [
      new ModuleFederationPlugin({
        // The CLI's name for publisher `superset`, name `chat-assistant`.
        name: 'superset_chatAssistant',
        filename: 'remoteEntry.[contenthash].js',
        exposes: {
          './index': './src/index.tsx',
        },
        // What the host provides (its own `shared` block); none is bundled.
        shared: {
          react: { singleton: true, import: false },
          '@apache-superset/core': { singleton: true, import: false },
          '@apache-superset/core/components': {
            singleton: true,
            import: false,
          },
        },
      }),
      ...(watching ? [new UpdateManifestPlugin()] : []),
    ],
  };
};
