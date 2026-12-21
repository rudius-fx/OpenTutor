"""v0.38.8：docx 的 OMML 公式（m:oMath）以前被 python-docx 静默丢掉。

2026-12-21 计网计算题：题干还在，但「公式：…」「解答：…」里的所有公式消失，
变成「公式：设 Hub 再生时延 、两站距离 、传播速度 ，则 ，故 。」「解答：，。」；
LLM 没公式可看，把 358.5m 的题算成了 205m。

修复：_docx_paragraph_text_with_math() 把段落里的 m:oMath 转成 $...$ LaTeX 内联。
"""

from __future__ import annotations

import io

from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from services.upload_utils import (
    _docx_paragraph_text_with_math,
    _omml_to_latex,
    extract_docx_text_from_bytes,
)


SUB_XML = (
    '<m:oMath %s><m:sSub><m:e><m:r><m:t>t</m:t></m:r></m:e>'
    "<m:sub><m:r><m:t>hub</m:t></m:r></m:sub></m:sSub></m:oMath>"
)


def test_omml_to_latex_subscript():
    el = parse_xml('<m:oMath %s><m:sSub><m:e><m:r><m:t>t</m:t></m:r></m:e>'
                   "<m:sub><m:r><m:t>hub</m:t></m:r></m:sub></m:sSub></m:oMath>" % nsdecls("m"))
    assert _omml_to_latex(el) == "{t}_{hub}"


def test_omml_to_latex_fraction_and_superscript():
    xml = (
        '<m:oMath %s>'
        "<m:sSub><m:e><m:r><m:t>t</m:t></m:r></m:e><m:sub><m:r><m:t>min</m:t></m:r></m:sub></m:sSub>"
        "<m:r><m:t>=</m:t></m:r>"
        "<m:f><m:num><m:sSub><m:e><m:r><m:t>L</m:t></m:r></m:e>"
        "<m:sub><m:r><m:t>min</m:t></m:r></m:sub></m:sSub></m:num>"
        "<m:den><m:r><m:t>R</m:t></m:r></m:den></m:f>"
        "<m:r><m:t>+</m:t></m:r>"
        "<m:sSup><m:e><m:r><m:t>10</m:t></m:r></m:e><m:sup><m:r><m:t>6</m:t></m:r></m:sup></m:sSup>"
        "</m:oMath>"
    ) % nsdecls("m")
    assert _omml_to_latex(parse_xml(xml)) == r"{t}_{min}=\frac{{L}_{min}}{R}+{10}^{6}"


def test_omml_symbols_are_latexified():
    xml = '<m:oMath %s><m:r><m:t>64×8</m:t></m:r></m:oMath>' % nsdecls("m")
    assert _omml_to_latex(parse_xml(xml)) == r"64\times 8"


def test_paragraph_text_inlines_omml_in_document_order():
    from docx import Document

    doc = Document()
    p = doc.add_paragraph()
    p.add_run("公式：设 Hub 再生时延 ")
    p._p.append(parse_xml(SUB_XML % nsdecls("m")))
    p.add_run("、两站距离 D，故 。")

    text = _docx_paragraph_text_with_math(p._p)
    assert text == "公式：设 Hub 再生时延 ${t}_{hub}$、两站距离 D，故 。"

    buf = io.BytesIO()
    doc.save(buf)
    extracted = extract_docx_text_from_bytes(buf.getvalue())
    assert "${t}_{hub}$" in extracted


def test_plain_paragraph_text_unchanged():
    from docx import Document

    doc = Document()
    doc.add_paragraph("就是普通文本，没有公式。")
    buf = io.BytesIO()
    doc.save(buf)
    assert extract_docx_text_from_bytes(buf.getvalue()) == "就是普通文本，没有公式。"


def test_omml_escapes_percent_nbsp_and_standard_math_funcs():
    # % 必须转义为 \% 防止 KaTeX 注释截断；\u00a0 转普通空格；log 下标转 \log_{2}
    xml = (
        f"<m:oMath {nsdecls('m')}>"
        "<m:r><m:t>η=100%≈7.54%\u00a0+</m:t></m:r>"
        "<m:sSub><m:e><m:r><m:t>log</m:t></m:r></m:e><m:sub><m:r><m:t>2</m:t></m:r></m:sub></m:sSub>"
        "<m:r><m:t>16</m:t></m:r>"
        "</m:oMath>"
    )
    out = _omml_to_latex(parse_xml(xml))
    assert r"100\%\approx 7.54\% +" in out
    assert "\u00a0" not in out
    assert r"\log_{2}16" in out
