/**
 * 选项文本的代码/易误吞 Markdown 探测工具（纯函数，零外部依赖）。
 *
 * 目标：
 * 1. `looksLikeBareCodeOption`: 识别未包反引号但明显属于代码声明/表达式/标识符的选项，
 *    让前端直接以等宽字体纯文本渲染（一眼分辨 `;` vs `,`、`0` vs `O`），避免 CommonMark 误解析。
 * 2. `hasAmbiguousMarkdownStart`: 识别不含反引号/公式但以 `>`/`-`/`*`/`#` 开头或含裸乘号
 *    （如 `> 0`、`a*b + c*d`）的选项，避免 CommonMark 吃掉比较符或乘号，同时不误伤 `**加粗**` / `*斜体*`。
 */

const CJK_RE = /[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]/g;

// 关键字后若紧跟常见英文功能词，属于自然语言句子（如 "double the array size", "class of algorithms"）
const ENGLISH_PROSE_FOLLOW_RE =
  /^(?:struct|typedef|int|char|double|float|void|const|def|class|function|return|enum|union|static|unsigned|signed|long|short|bool|auto|let|var|import|from)\s+(?:the|a|an|of|to|in|is|are|was|were|be|been|for|that|this|with|from|by|or|and|it|as|at|on|into|can|will|may|must|should|has|have|had)\b/i;

const CODE_KEYWORD_START_RE =
  /^(?:struct|typedef|enum|union|int|char|double|float|void|const|static|unsigned|signed|long|short|bool|def|class|function|return|public|private|protected|SELECT|INSERT|UPDATE|DELETE)\b/;

const BRACE_CODE_RE = /\{[^}]*(?:;|\.[A-Za-z_]\w*\s*=|->|\b(?:int|char|double|float|void|const|return)\b)[^}]*\}/;
const PREPROCESSOR_OR_PTR_RE =
  /(?:^|\s)#(?:include|define|ifdef|ifndef|endif|pragma)\b|->|::|\(\s*\*[A-Za-z_]\w*\s*\)\.|(?:\*\s*\([A-Za-z_][^)]+\))|(?:\b[A-Za-z_]\w*\s*\[[^\]]+\])/;
const CODE_OPERATORS_RE = /(?:==|!=|<=|>=|&&|\|\||<<|>>|\+=|-=|\*=|\/=|\+\+|--)/;
const FUNC_CALL_RE = /\b[A-Za-z_]\w*\s*\([^)]*\)\s*;?$/;
const BARE_IDENTIFIER_RE = /^(?:_[A-Za-z0-9_]+|[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|&[A-Za-z_]\w*|\*[A-Za-z_]\w*|'\\?.'|NULL|nullptr|EOF|sizeof\s*\([^)]+\))$/;

// 含成对操作数紧邻的裸乘号（如 a*b + c*d, 2*n*m），排除 **加粗** 与 *斜体*
const BARE_MULTIPLY_PAIR_RE = /[A-Za-z0-9_)\]]\*[A-Za-z0-9_(].*[A-Za-z0-9_)\]]\*[A-Za-z0-9_(]/;
const AMBIGUOUS_BLOCK_START_RE = /^(?:>\s*\S|-\s*\d|\*\s*[A-Za-z_(]|#\s+\S|---+\s*$)/;

// 成对出现的 LaTeX 行内/块级公式定界符 \(...\) 或 \[...\]
const PAIRED_LATEX_DELIM_RE = /\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]/;

export function looksLikeBareCodeOption(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed) return false;
  // 已含反引号或数学公式定界符时交由 MarkdownRenderer 精准渲染
  if (trimmed.includes("`") || trimmed.includes("$") || PAIRED_LATEX_DELIM_RE.test(trimmed)) {
    return false;
  }

  // 包含较多中文时属于自然语言表述，不强行切等宽
  const cjkCount = trimmed.match(CJK_RE)?.length ?? 0;
  if (cjkCount > 2) return false;

  if (BRACE_CODE_RE.test(trimmed)) return true;
  if (PREPROCESSOR_OR_PTR_RE.test(trimmed)) return true;
  if (BARE_IDENTIFIER_RE.test(trimmed)) return true;
  if (trimmed.endsWith(";") && /[A-Za-z_]\w*/.test(trimmed)) return true;
  if (CODE_OPERATORS_RE.test(trimmed) && /[A-Za-z0-9_)\]]/.test(trimmed)) return true;
  if (FUNC_CALL_RE.test(trimmed) && /^[A-Za-z_*&(]/.test(trimmed)) return true;

  if (CODE_KEYWORD_START_RE.test(trimmed)) {
    if (ENGLISH_PROSE_FOLLOW_RE.test(trimmed)) return false;
    // 关键字开头后紧跟合法标识符、指针符号、花括号或分号
    if (/^(?:[A-Za-z_]\w*\s+){1,3}[*&A-Za-z_{]/.test(trimmed) && !/[.!?]$/.test(trimmed)) {
      return true;
    }
  }

  return false;
}

export function hasAmbiguousMarkdownStart(text: string): boolean {
  const trimmed = text.trim();
  if (!trimmed) return false;
  if (trimmed.includes("`") || trimmed.includes("$") || PAIRED_LATEX_DELIM_RE.test(trimmed)) {
    return false;
  }
  // 合法 **加粗** 不绕过
  if (/\*\*[^*]+\*\*/.test(trimmed)) return false;
  if (AMBIGUOUS_BLOCK_START_RE.test(trimmed)) return true;
  if (BARE_MULTIPLY_PAIR_RE.test(trimmed)) return true;
  return false;
}
