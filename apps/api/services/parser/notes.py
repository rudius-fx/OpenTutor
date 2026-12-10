"""AI Notes restructuring service.

Takes content tree nodes and restructures them based on user preferences.
Supports formats: bullet_point, table, mind_map, step_by_step, summary.

Phase 0-B: LLM-based restructuring with Mermaid/KaTeX output.
Reference: textbook_quality project for content generation pipeline.
"""

from services.llm.router import get_llm_client

# Format-specific system prompts for note restructuring
FORMAT_PROMPTS = {
    "bullet_point": """Restructure the following content into clear, hierarchical bullet points.
Use markdown formatting:
- Main points as top-level bullets
- Sub-points indented with proper hierarchy
- Bold key terms
- Keep it concise but comprehensive""",

    "table": """Restructure the following content into markdown tables where appropriate.
- Use tables for comparisons, definitions, properties, or any structured data
- Include a brief intro paragraph before each table
- Bold headers and key terms""",

    "mind_map": """Restructure the following content as a Mermaid.js mind map diagram.
Output valid Mermaid mindmap syntax that can be rendered.
Example format:
```mermaid
mindmap
  root((Topic))
    Branch 1
      Sub-point
      Sub-point
    Branch 2
      Sub-point
```
Also include a brief text summary after the diagram.""",

    "step_by_step": """Restructure the following content as numbered steps or a process flow.
- Number each step clearly
- Include prerequisites if any
- Use arrows (→) to show flow/dependencies
- For complex processes, include a Mermaid flowchart:
```mermaid
graph TD
    A[Step 1] --> B[Step 2]
```""",

    "summary": """Create a concise summary of the following content.
- Start with a one-sentence overview
- List 3-5 key takeaways
- Include any important formulas using KaTeX: $formula$
- End with connections to other concepts if applicable""",
}

VISUAL_PROMPT = """You are an expert at choosing the best visual representation for educational content.
When the content includes:
- Processes/workflows → use Mermaid flowchart (graph TD)
- Comparisons → use markdown tables
- Hierarchies/taxonomies → use Mermaid mindmap
- Mathematical formulas → use KaTeX ($...$) or ($$...$$)
- Relationships → prefer concise bullets or a simple markdown table

Mermaid rules:
- Prefer only Mermaid mindmap or graph TD for notes
- Keep ALL Mermaid node labels (both mindmap AND graph TD) short and plain-text only
- NEVER put code snippets, JSON, braces (`{}`), semicolons (`;`), quotes, markdown formatting, or long examples inside ANY Mermaid node
- Put concrete examples, code blocks, corrections, and detailed explanations in normal markdown below the diagram

Always output valid Mermaid syntax wrapped in ```mermaid blocks.
Always output valid KaTeX wrapped in $ or $$ delimiters."""


def build_notes_system_prompt(
    note_format: str = "bullet_point",
    visual_preference: str = "auto",
) -> str:
    """构造 AI 笔记增强重构的 system prompt（笔记锚定 + 举一反三 + 勘误避坑 + 紧邻延伸）。"""
    format_prompt = FORMAT_PROMPTS.get(note_format, FORMAT_PROMPTS["bullet_point"])
    visual_block = f"\n\n{VISUAL_PROMPT}" if visual_preference == "auto" else ""

    if note_format == "summary":
        pedagogy_rules = """Pedagogical enhancement rules (compact summary mode):
- Preserve all valid core concepts from the original notes, abstracting general rules/syntax patterns instead of parroting only the source's concrete example names/variables
- Add 1 brief fresh micro-example from a DIFFERENT domain/naming than the source to illustrate transfer
- Include a short "Pitfalls & Corrections" (or Chinese "易错点与勘误") block: gently correct any syntax/concept typo in the original notes if present, otherwise note 1-2 highest-frequency pitfalls
- Add 1-2 concise adjacent-topic takeaways labeled `[延伸]` (or `[Extension]` for English notes) directly tied to the same concept; NEVER drift into unrelated chapters
- Keep the entire summary tight and high-density (concise enough for quick review)"""
    else:
        pedagogy_rules = """Pedagogical enhancement rules (anchored transfer & adjacent extension):
- Preserve all valid core concepts from the original notes, but first abstract the general syntax template / core principle rather than merely repeating the source's concrete example identifiers
- Add a "Transfer Examples" (or Chinese "举一反三") section with 1-2 fresh examples using DIFFERENT domains/identifiers from the source (e.g., if the source only uses `date`/`today`, use fresh scenarios like `Student`/`Point`/`Book`)
- Add a "Pitfalls & Corrections" (or Chinese "易错点与勘误") section: if the original notes contain syntax errors, subtle bugs, or misleading details, politely flag them and show the correct form; otherwise summarize 2-3 high-frequency pitfalls for this topic
- Add an "Adjacent Extensions" (or Chinese "紧邻延伸") section with each item clearly tagged `[延伸]` (or `[Extension]` for English notes): ONLY add immediately adjacent, high-value practical nuances of the SAME topic (<= 30% of the note; NEVER jump to unrelated chapters)
- Keep explanations crisp, high-density, and well-structured without filler"""

    visual_important = (
        "- Include Mermaid diagrams and KaTeX formulas where they add value, keeping ALL Mermaid node labels (both `mindmap` and `graph TD`) short and plain-text only (NEVER put code, braces `{}`, semicolons `;`, or quotes in Mermaid nodes; place code examples, corrections, and `[延伸]` details in markdown below the diagram)"
        if visual_preference != "none"
        else "- Do NOT force Mermaid diagrams; use clean markdown text, tables, code blocks, and KaTeX formulas where helpful"
    )

    return f"""You are OpenTutor, an AI study assistant that restructures and enriches learning materials.

{format_prompt}{visual_block}

{pedagogy_rules}

Important:
- Match the primary language of the original notes (write Chinese notes for Chinese materials, English for English materials, preserving code snippets and technical terms as written)
- Use proper markdown formatting and fenced code blocks for code
{visual_important}"""


async def restructure_notes(
    content: str,
    title: str,
    note_format: str = "bullet_point",
    visual_preference: str = "auto",
) -> str:
    """Restructure content based on user preference format.

    Args:
        content: Raw content text from content tree node
        title: Section title for context
        note_format: One of bullet_point, table, mind_map, step_by_step, summary
        visual_preference: "auto" lets AI decide, or specify mermaid/katex/table/none

    Returns:
        Restructured content as markdown string (may include Mermaid/KaTeX)
    """
    system_prompt = build_notes_system_prompt(note_format, visual_preference)
    user_message = f"## {title}\n\n{content}"

    client = get_llm_client()
    result, _ = await client.chat(system_prompt, user_message)
    return result


async def restructure_content_tree(
    nodes: list[dict],
    note_format: str = "bullet_point",
    visual_preference: str = "auto",
) -> list[dict]:
    """Restructure all content tree nodes.

    Args:
        nodes: List of content tree node dicts with 'title' and 'content'
        note_format: User's preferred format
        visual_preference: Visual rendering preference

    Returns:
        Same nodes with 'ai_content' field added
    """
    results = []
    for node in nodes:
        if node.get("content"):
            ai_content = await restructure_notes(
                node["content"],
                node["title"],
                note_format,
                visual_preference,
            )
            results.append({**node, "ai_content": ai_content})
        else:
            results.append(node)
    return results
