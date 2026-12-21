import { describe, expect, it } from "vitest";
import { hasAmbiguousMarkdownStart, looksLikeBareCodeOption } from "./code-detect";

describe("looksLikeBareCodeOption", () => {
  it("detects bare C/Python code statements, declarations, pointers and identifiers", () => {
    expect(looksLikeBareCodeOption("struct Book { int id; double price; };")).toBe(true);
    expect(looksLikeBareCodeOption("struct Book { int id, double price; };")).toBe(true);
    expect(looksLikeBareCodeOption("struct { int id; double price; } Book;")).toBe(true);
    expect(looksLikeBareCodeOption("struct Book item;")).toBe(true);
    expect(looksLikeBareCodeOption("Book struct item;")).toBe(true);
    expect(looksLikeBareCodeOption("{.id = 1, .price = 9.9}")).toBe(true);
    expect(looksLikeBareCodeOption("(*p).year")).toBe(true);
    expect(looksLikeBareCodeOption("*(p + 1)")).toBe(true);
    expect(looksLikeBareCodeOption("p->price")).toBe(true);
    expect(looksLikeBareCodeOption("arr[i]")).toBe(true);
    expect(looksLikeBareCodeOption("#define MAX 100")).toBe(true);
    expect(looksLikeBareCodeOption('printf("%d", x)')).toBe(true);
    expect(looksLikeBareCodeOption("_abc")).toBe(true);
    expect(looksLikeBareCodeOption("&today")).toBe(true);
    expect(looksLikeBareCodeOption("'\\0'")).toBe(true);
  });

  it("does not misclassify English prose, Chinese prose, or explicit Markdown/KaTeX", () => {
    expect(looksLikeBareCodeOption("double the array size")).toBe(false);
    expect(looksLikeBareCodeOption("class of algorithms")).toBe(false);
    expect(looksLikeBareCodeOption("void the result")).toBe(false);
    expect(looksLikeBareCodeOption("int is 4 bytes")).toBe(false);
    expect(looksLikeBareCodeOption("A sorted list")).toBe(false);
    expect(looksLikeBareCodeOption("标识符不能以数字开头")).toBe(false);
    expect(looksLikeBareCodeOption("使用 `struct Book` 声明变量")).toBe(false);
    expect(looksLikeBareCodeOption("$x^2 + y^2 = r^2$")).toBe(false);
    expect(looksLikeBareCodeOption("\\(x <= 0\\)")).toBe(false);
    expect(looksLikeBareCodeOption("\\[a*b + c*d\\]")).toBe(false);
    expect(looksLikeBareCodeOption("42")).toBe(false);
  });

  it("still detects code with unpaired backslash-paren", () => {
    expect(looksLikeBareCodeOption("x <= \\(1")).toBe(true);
  });
});

describe("hasAmbiguousMarkdownStart", () => {
  it("detects bare comparison/operator prefixes and paired bare multiplication", () => {
    expect(hasAmbiguousMarkdownStart("> 0")).toBe(true);
    expect(hasAmbiguousMarkdownStart("- 1")).toBe(true);
    expect(hasAmbiguousMarkdownStart("* p")).toBe(true);
    expect(hasAmbiguousMarkdownStart("# define")).toBe(true);
    expect(hasAmbiguousMarkdownStart("---")).toBe(true);
    expect(hasAmbiguousMarkdownStart("a*b + c*d")).toBe(true);
  });

  it("does not bypass legitimate Markdown bold/italic or plain prose", () => {
    expect(hasAmbiguousMarkdownStart("这是 **正确** 的写法")).toBe(false);
    expect(hasAmbiguousMarkdownStart("强调 *核心概念* 即可")).toBe(false);
    expect(hasAmbiguousMarkdownStart("`> 0`")).toBe(false);
    expect(hasAmbiguousMarkdownStart("$a*b + c*d$")).toBe(false);
    expect(hasAmbiguousMarkdownStart("\\(a*b + c*d\\)")).toBe(false);
    expect(hasAmbiguousMarkdownStart("\\[a*b + c*d\\]")).toBe(false);
    expect(hasAmbiguousMarkdownStart("普通选项文本")).toBe(false);
  });
});
