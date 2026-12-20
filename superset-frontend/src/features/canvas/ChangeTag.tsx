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
import { useTheme } from "@apache-superset/core/theme";
import { Tag } from "@superset-ui/core/components";
import { MARKS } from "./changeMarks";
import type { DraftChange } from "./types";

/**
 * What was done to a widget in a draft, as a tag. The kind's colour fills
 * and outlines it; the word is in the body text colour, which the lighter
 * status hues cannot carry at a readable contrast.
 */
export default function ChangeTag({
  kind,
  className,
  "data-test": dataTest,
}: {
  kind: DraftChange["kind"];
  className?: string;
  "data-test"?: string;
}) {
  const theme = useTheme();
  return (
    <Tag
      color={MARKS[kind].color}
      variant="outlined"
      style={{ color: theme.colorText }}
      className={className}
      data-test={dataTest}
    >
      {MARKS[kind].label()}
    </Tag>
  );
}
