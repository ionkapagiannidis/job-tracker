"""Edit the text of a .docx in place, paragraph by paragraph, keeping its layout (standard library only).

paragraphs(path)        -> [{i, text, has_link}] for every editable paragraph (body, tables, text boxes).
apply_edits(src, dst, edits)  edits: [{"op": "replace"|"delete"|"insert_after", "i": int, "text": str}]
    replace       new text goes into the paragraph's first text run (its formatting is kept); other runs are
                  emptied. "\t" and "\n" in the text become Word tabs and line breaks.
    delete        removes the paragraph (or empties it when it is the only paragraph in a table cell).
    insert_after  adds a copy of paragraph i (same style, bullet and run formatting) with the new text.
build_docx(markdown, dst)   a clean, simple Word file from markdown (#, ##, ###, "- " bullets, **bold**).

The XML is edited as text, not re-serialised, so Word's namespace declarations stay exactly as they were.
"""
import html
import re
import zipfile

_P_TOKEN = re.compile(r"<w:p(?=[\s>/])[^>]*?/>|<w:p(?=[\s>])[^>]*>|</w:p>")
_T_RE = re.compile(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>|<w:t(?:\s[^>]*)?/>", re.S)
_FALLBACK = re.compile(r"<mc:Fallback\b.*?</mc:Fallback>", re.S)
_DOC = "word/document.xml"


def _read(path) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read(_DOC).decode("utf-8")


def _spans(xml: str):
    """Innermost paragraphs as (start, end) offsets, skipping mc:Fallback copies of text boxes."""
    fallback = [(m.start(), m.end()) for m in _FALLBACK.finditer(xml)]
    stack, out = [], []
    for m in _P_TOKEN.finditer(xml):
        tok = m.group(0)
        if tok.endswith("/>"):  # <w:p/>: empty paragraph
            if stack:
                stack[-1][1] = True
            out.append((m.start(), m.end()))
            continue
        if tok == "</w:p>":
            if not stack:
                continue
            start, has_child = stack.pop()
            if stack:
                stack[-1][1] = True
            if not has_child:
                out.append((start, m.end()))
        else:
            stack.append([m.start(), False])
    out.sort()
    return [s for s in out if not any(a <= s[0] < b for a, b in fallback)]


def _text(p: str) -> str:
    p = re.sub(r"<w:tab/>", "<w:t>\t</w:t>", p)
    p = re.sub(r"<w:(?:br|cr)(?:\s[^>]*)?/>", "<w:t>\n</w:t>", p)
    return html.unescape("".join(m.group(1) or "" for m in _T_RE.finditer(p)))


def paragraphs(path) -> list:
    xml = _read(path)
    out = []
    for i, (a, b) in enumerate(_spans(xml)):
        p = xml[a:b]
        out.append({"i": i, "text": _text(p), "has_link": "<w:hyperlink" in p})
    return out


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _runs_xml(text: str) -> str:
    """Text for inside a w:t start tag: tabs / line breaks become their own elements."""
    parts = []
    for li, line in enumerate(text.split("\n")):
        if li:
            parts.append('</w:t><w:br/><w:t xml:space="preserve">')
        for ti, seg in enumerate(line.split("\t")):
            if ti:
                parts.append('</w:t><w:tab/><w:t xml:space="preserve">')
            parts.append(_esc(seg))
    return "".join(parts)


def _set_text(p: str, text: str) -> str:
    if p.endswith("/>"):  # <w:p/>
        p = p[:-2] + "></w:p>"
    # drop the run-level tabs / breaks (the new text carries its own); tab STOPS in w:tabs have attributes
    p = re.sub(r"<w:tab/>|<w:br/>|<w:cr/>", "", p)
    first = [True]

    def sub(m):
        if first[0]:
            first[0] = False
            return f'<w:t xml:space="preserve">{_runs_xml(text)}</w:t>'
        return "<w:t></w:t>"
    new = _T_RE.sub(sub, p)
    if first[0]:  # the paragraph had no text run: add one before </w:p>, with the paragraph mark's formatting
        rpr = re.search(r"<w:pPr>.*?(<w:rPr>.*?</w:rPr>).*?</w:pPr>", p, re.S)
        run = f'<w:r>{rpr.group(1) if rpr else ""}<w:t xml:space="preserve">{_runs_xml(text)}</w:t></w:r>'
        new = new[: new.rfind("</w:p>")] + run + "</w:p>"
    return new


def apply_edits(src, dst, edits) -> dict:
    """Returns {"applied": n, "skipped": [reasons]}."""
    xml = _read(src)
    spans = _spans(xml)
    by_i = {}
    skipped = []
    for e in edits or []:
        i = e.get("i")
        if not isinstance(i, int) or not 0 <= i < len(spans):
            skipped.append(f"no paragraph {i}")
            continue
        by_i.setdefault(i, []).append(e)
    applied = 0
    for i in sorted(by_i, reverse=True):  # back to front: earlier offsets stay valid
        a, b = spans[i]
        p = xml[a:b]
        new_p, inserts = p, []
        for e in by_i[i]:
            op = e.get("op") or "replace"
            text = str(e.get("text") or "")
            if op == "replace":
                if text != _text(p):
                    new_p = _set_text(p, text)
                    applied += 1
            elif op == "delete":
                only_in_cell = re.search(r"(<w:tc>|</w:tcPr>)\s*$", xml[:a]) and xml[b:].lstrip().startswith("</w:tc>")
                new_p = _set_text(p, "") if only_in_cell else ""
                applied += 1
            elif op == "insert_after":
                inserts.append(_set_text(p, text))
                applied += 1
            else:
                skipped.append(f"unknown op {op}")
        xml = xml[:a] + new_p + "".join(inserts) + xml[b:]
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = xml.encode("utf-8") if item.filename == _DOC else zin.read(item.filename)
            zout.writestr(item, data)
    return {"applied": applied, "skipped": skipped}


# ---------------------------------------------------------------- clean template from markdown
_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {_W}>
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="21"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="40"/></w:pPr><w:rPr><w:b/><w:sz w:val="36"/><w:color w:val="1F2A44"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="60"/><w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="1F2A44"/></w:pBdr></w:pPr><w:rPr><w:b/><w:caps/><w:sz w:val="22"/><w:color w:val="1F2A44"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr><w:keepNext/><w:spacing w:before="120" w:after="20"/></w:pPr><w:rPr><w:b/><w:sz w:val="21"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Bullet"><w:name w:val="Bullet"/><w:basedOn w:val="Normal"/><w:pPr><w:spacing w:after="30"/><w:ind w:left="284" w:hanging="227"/></w:pPr></w:style>
</w:styles>"""


def _inline(text: str) -> str:
    out = []
    for k, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        if part:
            rpr = "<w:rPr><w:b/></w:rPr>" if k % 2 else ""
            out.append(f'<w:r>{rpr}<w:t xml:space="preserve">{_runs_xml(part)}</w:t></w:r>')
    return "".join(out)


def build_docx(markdown: str, dst) -> None:
    body = []
    for raw in (markdown or "").splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        style, text = None, line.strip()
        if text.startswith("### "):
            style, text = "Heading2", text[4:]
        elif text.startswith("## "):
            style, text = "Heading1", text[3:]
        elif text.startswith("# "):
            style, text = "Title", text[2:]
        elif re.match(r"^[-*•]\s+", text):
            style, text = "Bullet", "•\t" + re.sub(r"^[-*•]\s+", "", text)
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body.append(f"<w:p>{ppr}{_inline(text)}</w:p>")
    doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {_W}><w:body>{"".join(body)}'
           '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1000" w:right="1000" w:bottom="1000" '
           'w:left="1000" w:header="500" w:footer="500" w:gutter="0"/></w:sectPr></w:body></w:document>')
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CT)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
        z.writestr("word/styles.xml", _STYLES)
        z.writestr(_DOC, doc)
