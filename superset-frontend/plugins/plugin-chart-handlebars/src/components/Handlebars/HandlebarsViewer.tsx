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
import { t } from '@apache-superset/core/translation';
import { styled } from '@apache-superset/core/theme';
import { getNumberFormatter } from '@superset-ui/core';
import { SafeMarkdown } from '@superset-ui/core/components';
import { extendedDayjs as dayjs } from '@superset-ui/core/utils/dates';
import Handlebars from 'handlebars';
import { useMemo, useState } from 'react';
import { isPlainObject } from 'lodash-es';
import Helpers from 'just-handlebars-helpers';
import HandlebarsGroupBy from 'handlebars-group-by';
import { getDeploymentHelpers } from './deploymentHelpers';

export interface HandlebarsViewerProps {
  templateSource: string;
  /** CSS from the chart's CSS Styles control, already wrapped in a `<style>` tag. */
  styleSource?: string;
  data: any;
}

const ErrorMessage = styled.pre`
  white-space: pre-wrap;
`;

// Handlebars turns a template into a JavaScript function at render time. A
// Content Security Policy whose script-src has no 'unsafe-eval' makes the
// browser refuse that step with an EvalError, whose message differs by
// browser and does not say what to do about it.
const isCodeGenerationBlocked = (error: unknown) =>
  error instanceof EvalError || (error as Error | null)?.name === 'EvalError';

export const HandlebarsViewer = ({
  templateSource,
  styleSource,
  data,
}: HandlebarsViewerProps) => {
  const [rendered, setRendered] = useState<{
    template: string;
    style: string;
  } | null>(null);
  const [error, setError] = useState('');
  const appContainer = document.getElementById('app');
  const { common } = JSON.parse(
    appContainer?.getAttribute('data-bootstrap') || '{}',
  );
  const htmlSanitization = common?.conf?.HTML_SANITIZATION ?? true;
  const htmlSchemaOverrides =
    common?.conf?.HTML_SANITIZATION_SCHEMA_EXTENSIONS || {};

  useMemo(() => {
    try {
      // The two sources are compiled separately so that Handlebars whitespace
      // control (`~`) in one cannot strip text from the other, while
      // expressions in the CSS field still expand.
      // Helpers of the deployment go to this render only. Handlebars looks a
      // name up in them before its own, so they also win over built-in ones,
      // and it looks for a helper before a field of the context, so `{{name}}`
      // is the helper `name` even when the row has a column called `name`.
      const runtimeOptions = { helpers: getDeploymentHelpers() };
      const template = Handlebars.compile(templateSource)(data, runtimeOptions);
      const style = styleSource
        ? Handlebars.compile(styleSource)(data, runtimeOptions)
        : '';
      setRendered({ template, style });
      setError('');
    } catch (error) {
      setRendered(null);
      setError(
        isCodeGenerationBlocked(error)
          ? t(
              "This chart can't render because the Content Security Policy blocks the code Handlebars generates from templates. Ask your administrator about allowing 'unsafe-eval' in script-src.",
            )
          : // A helper can throw anything, and only an Error has a message.
            error instanceof Error
            ? error.message
            : String(error),
      );
    }
  }, [templateSource, styleSource, data]);

  if (error) {
    return <ErrorMessage>{error}</ErrorMessage>;
  }

  if (rendered) {
    // The template and the CSS render as two separate Markdown documents so
    // that neither source can affect how the other is parsed: joined into one
    // document, a template could pull the `<style>` tag into its own block or
    // leave a construct open that swallows it, and blank lines in the CSS then
    // re-opened Markdown parsing mid-stylesheet. react-markdown emits no
    // wrapper element, so the chart's DOM is the same flat sequence a single
    // document produced: the style block renders second to keep the template
    // first, where positional selectors expect it, and to let the CSS
    // control's rules win the cascade over any `<style>` in the template.
    return (
      <>
        <SafeMarkdown
          source={rendered.template}
          htmlSanitization={htmlSanitization}
          htmlSchemaOverrides={htmlSchemaOverrides}
        />
        {rendered.style ? (
          <SafeMarkdown
            source={rendered.style}
            htmlSanitization={htmlSanitization}
            htmlSchemaOverrides={htmlSchemaOverrides}
          />
        ) : null}
      </>
    );
  }
  return <p>{t('Loading...')}</p>;
};

//  usage: {{ dateFormat my_date format="MMMM YYYY" }}
Handlebars.registerHelper('dateFormat', function (context, block) {
  const f = block.hash.format || 'YYYY-MM-DD';
  return dayjs(context).format(f);
});

// usage: {{  }}
Handlebars.registerHelper('stringify', (obj: any, obj2: any) => {
  // calling without an argument
  if (obj2 === undefined)
    throw new Error('Please call with an object. Example: `stringify myObj`');
  return isPlainObject(obj) ? JSON.stringify(obj) : String(obj);
});

// usage: {{formatNumber my_number}} or {{formatNumber my_number 'de-DE'}}
Handlebars.registerHelper(
  'formatNumber',
  (number: unknown, locale: unknown) => {
    if (typeof number !== 'number') {
      return number;
    }
    // Handlebars always passes its options object as the final argument, so
    // `locale` is only a locale when it is a string. Without one, follow the
    // deployment's `D3_FORMAT` config like other charts do, not the browser.
    if (typeof locale !== 'string' || !locale) {
      return getNumberFormatter(',.3~f')(number);
    }
    // `toLocaleString` throws on underscores (`de_DE`).
    return number.toLocaleString(locale.replace(/_/g, '-'));
  },
);

// usage: {{parseJson jsonString}}
Handlebars.registerHelper('parseJson', (jsonString: string) => {
  try {
    return JSON.parse(jsonString);
  } catch (error) {
    if (error instanceof Error) {
      error.message = `Invalid JSON string: ${error.message}`;
      throw error;
    }
    throw new Error(`Invalid JSON string: ${String(error)}`);
  }
});

Helpers.registerHelpers(Handlebars);
HandlebarsGroupBy.register(Handlebars);

// `just-handlebars-helpers` registers a `formatDate` helper that lazily
// resolves `moment` via `global.moment` / `require('moment/min/moment-with-locales')`.
// The bundled viewer switched to dayjs and never satisfies that lookup, so the
// original helper throws "... is not a function" (see #32960). Re-register a
// dayjs-backed `formatDate` with the same `{{formatDate formatString date [locale]}}`
// signature so existing templates keep rendering.
Handlebars.registerHelper('formatDate', (formatString, date, localeString) => {
  const format = typeof formatString === 'string' ? formatString : '';
  const instance = dayjs(date ?? new Date());
  // Handlebars always passes its options object as the final argument, so a
  // locale is only present when the caller supplied an explicit string.
  // Note: `extendedDayjs` only loads the `en` locale, so passing a non-English
  // locale here quietly falls back to English unless that locale bundle has
  // been imported elsewhere; dayjs's instance `.locale()` is a no-op otherwise.
  return typeof localeString === 'string'
    ? instance.locale(localeString).format(format)
    : instance.format(format);
});
