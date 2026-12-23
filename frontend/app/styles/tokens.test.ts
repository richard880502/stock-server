import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { expect, it } from "vitest";

const dir = fileURLToPath(new URL(".", import.meta.url));

/** An undefined variable is dropped silently and the text falls back to the inherited weight. */
it("defines every font weight the style sheets use", () => {
  const css = readdirSync(dir).filter((name) => name.endsWith(".css")).map((name) => readFileSync(dir + name, "utf8")).join("\n");
  const used = new Set([...css.matchAll(/var\((--weight-[\w-]+)\)/g)].map((match) => match[1]));
  const defined = new Set([...css.matchAll(/(--weight-[\w-]+):/g)].map((match) => match[1]));
  expect([...used].filter((name) => !defined.has(name))).toEqual([]);
});
