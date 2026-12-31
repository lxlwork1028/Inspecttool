"""Restrained ops-style Word (.docx) inspection report generator following srv_inspect_tool spec.

Design principles:
- White background, dark text, thin gray borders, subtle header/label tint (#F2F2F2 / #F7F7F7).
- NO heavy dark-blue banners, NO colored status cell backgrounds, NO Emoji, NO AI-flavored wording.
- Text-only semantic colors for status values.
- A4 portrait, Calibri + Microsoft YaHei, fixed table widths, tblHeader, cantSplit, keepNext.
- Cover hides header/footer (titlePg); body footer displays native PAGE / NUMPAGES fields.
- Delivery Word shows dates only (no HH:MM:SS), omits generation timestamp, matrix legend, and footnotes.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Cm, Pt, RGBColor

from app.config import BASE_DIR, get_brand_logo_path


def _configure_chart_fonts() -> None:
    from matplotlib import font_manager

    font_names: list[str] = []
    for fdir in (BASE_DIR / "templates" / "fonts", BASE_DIR / "fonts"):
        if not fdir.is_dir():
            continue
        for fpath in sorted(fdir.iterdir()):
            if fpath.suffix.lower() in {".ttf", ".otf", ".ttc"}:
                try:
                    font_manager.fontManager.addfont(str(fpath))
                    prop = font_manager.FontProperties(fname=str(fpath))
                    nm = prop.get_name()
                    if nm and nm not in font_names:
                        font_names.append(nm)
                except Exception:
                    continue
    plt.rcParams["font.sans-serif"] = [
        *font_names,
        "Microsoft YaHei",
        "SimHei",
        "DengXian",
        "Noto Sans CJK SC",
        "Noto Sans SC",
        "WenQuanYi Zen Hei",
        "WenQuanYi Micro Hei",
        "Source Han Sans SC",
        "DejaVu Sans",
    ]
    plt.rcParams["axes.unicode_minus"] = False


_configure_chart_fonts()

# Restrained palette matching srv_inspect_tool/internal/report/docx.go
HEX_TITLE = "1F2937"
HEX_TEXT = "262626"
HEX_MUTED = "666666"
HEX_LINE = "BFBFBF"
HEX_LINE_DK = "7F7F7F"
HEX_HDR_BG = "F2F2F2"
HEX_LABEL_BG = "F7F7F7"

# Text-only status colors (no colored cell backgrounds)
CLR_OK_HEX = "2E7D32"
CLR_INFO_HEX = "4A6572"
CLR_WARN_HEX = "B26A00"
CLR_CRIT_HEX = "B71C1C"
CLR_FAIL_HEX = "595959"
CLR_SKIP_HEX = "7F7F7F"

# Low-saturation chart colors
CHART_OK = "#5B8C6E"
CHART_WARN = "#C99746"
CHART_CRIT = "#B85252"
CHART_GRAY = "#8B95A1"


def _rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


CLR_TITLE = _rgb(HEX_TITLE)
CLR_TEXT = _rgb(HEX_TEXT)
CLR_MUTED = _rgb(HEX_MUTED)

FONT_LATIN = "Calibri"
FONT_CJK = "微软雅黑"
CONTENT_WIDTH_CM = 17.6  # A4 21.0 - 2 * 1.7cm margins


def _set_run_font(run: Any, size_pt: float = 9.5, bold: bool = False, color: RGBColor = CLR_TEXT) -> None:
    run.font.name = FONT_LATIN
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:ascii"), FONT_LATIN)
    rfonts.set(qn("w:hAnsi"), FONT_LATIN)
    rfonts.set(qn("w:eastAsia"), FONT_CJK)
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.font.color.rgb = color


def _set_cell_bg(cell: Any, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:shd")):
        tcPr.remove(old)
    tcPr.append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>'))


def _set_cell_padding(cell: Any, top: int = 70, bottom: int = 70, left: int = 95, right: int = 95) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:tcMar")):
        tcPr.remove(old)
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table: Any, inner: str = HEX_LINE, outer: str = HEX_LINE_DK) -> None:
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="6" w:space="0" w:color="{outer}"/>'
        f'  <w:bottom w:val="single" w:sz="6" w:space="0" w:color="{outer}"/>'
        f'  <w:left w:val="single" w:sz="4" w:space="0" w:color="{inner}"/>'
        f'  <w:right w:val="single" w:sz="4" w:space="0" w:color="{inner}"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{inner}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{inner}"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def _set_table_borderless(table: Any) -> None:
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    tblPr.append(parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '  <w:top w:val="none"/><w:bottom w:val="none"/>'
        '  <w:left w:val="none"/><w:right w:val="none"/>'
        '  <w:insideH w:val="none"/><w:insideV w:val="none"/>'
        '</w:tblBorders>'
    ))


def _apply_fixed_table_widths(table: Any, widths_cm: list[float]) -> None:
    """Enforce tblLayout=fixed and explicit tblGrid/tcW in twips for consistent Word/WPS rendering."""
    table.autofit = False
    tbl = table._tbl
    tblPr = tbl.tblPr
    total_twips = sum(int(round(w * 566.929)) for w in widths_cm)
    for tag in ("w:tblW", "w:tblLayout"):
        for old in tblPr.findall(qn(tag)):
            tblPr.remove(old)
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(total_twips))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)
    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    tblPr.append(tblLayout)

    for old_grid in tbl.findall(qn("w:tblGrid")):
        tbl.remove(old_grid)
    grid = OxmlElement("w:tblGrid")
    for w in widths_cm:
        col = OxmlElement("w:gridCol")
        col.set(qn("w:w"), str(int(round(w * 566.929))))
        grid.append(col)
    tblPr.addnext(grid)

    for row in table.rows:
        seen_tcs: set[int] = set()
        for idx, cell in enumerate(row.cells):
            if id(cell._tc) in seen_tcs:
                continue
            seen_tcs.add(id(cell._tc))
            if idx < len(widths_cm):
                tcPr = cell._tc.get_or_add_tcPr()
                for old_tcw in tcPr.findall(qn("w:tcW")):
                    tcPr.remove(old_tcw)
                tcW = OxmlElement("w:tcW")
                tcW.set(qn("w:w"), str(int(round(widths_cm[idx] * 566.929))))
                tcW.set(qn("w:type"), "dxa")
                tcPr.append(tcW)


def _mark_header_row(row: Any) -> None:
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))
    trPr.append(OxmlElement("w:cantSplit"))


def _mark_cant_split(row: Any) -> None:
    row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))


def _keep_rows_together(table: Any) -> None:
    """Set keepNext on paragraphs of rows 0..N-2 so compact tables don't split across pages."""
    rows = table.rows
    for row in rows[:-1]:
        for cell in row.cells:
            for p in cell.paragraphs:
                p.paragraph_format.keep_with_next = True


def _add_xml_field(paragraph: Any, field_name: str, size_pt: float = 8.0, color: RGBColor = CLR_MUTED) -> None:
    r_begin = paragraph.add_run()
    _set_run_font(r_begin, size_pt=size_pt, color=color)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    r_begin._r.append(fld_begin)

    r_instr = paragraph.add_run()
    _set_run_font(r_instr, size_pt=size_pt, color=color)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_name} "
    r_instr._r.append(instr)

    r_sep = paragraph.add_run()
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    r_sep._r.append(fld_sep)

    r_val = paragraph.add_run("1")
    _set_run_font(r_val, size_pt=size_pt, color=color)

    r_end = paragraph.add_run()
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    r_end._r.append(fld_end)


def _setup_page_and_headers(doc: Document, header_text: str) -> None:
    for section in doc.sections:
        section.page_width = Cm(21.0)
        section.page_height = Cm(29.7)
        section.left_margin = Cm(1.7)
        section.right_margin = Cm(1.7)
        section.top_margin = Cm(1.8)
        section.bottom_margin = Cm(1.8)
        section.different_first_page_header_footer = True

        # Empty cover header/footer
        section.first_page_header.paragraphs[0].text = ""
        section.first_page_footer.paragraphs[0].text = ""

        hp = section.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        _set_run_font(hp.add_run(header_text), size_pt=8.0, color=CLR_MUTED)
        hp._p.get_or_add_pPr().append(
            parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="4" w:space="3" w:color="{HEX_LINE}"/></w:pBdr>')
        )

        fp = section.footer.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(fp.add_run("第 "), size_pt=8.0, color=CLR_MUTED)
        _add_xml_field(fp, "PAGE", size_pt=8.0, color=CLR_MUTED)
        _set_run_font(fp.add_run(" 页 / 共 "), size_pt=8.0, color=CLR_MUTED)
        _add_xml_field(fp, "NUMPAGES", size_pt=8.0, color=CLR_MUTED)
        _set_run_font(fp.add_run(" 页"), size_pt=8.0, color=CLR_MUTED)


def _add_h1(doc: Document, text: str) -> Any:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(14)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    _set_run_font(p.add_run(text), size_pt=13.0, bold=True, color=CLR_TITLE)
    p._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="3" w:color="{HEX_LINE_DK}"/></w:pBdr>')
    )
    return p


def _add_h2(doc: Document, text: str) -> Any:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(3)
    p.paragraph_format.keep_with_next = True
    _set_run_font(p.add_run(text), size_pt=10.5, bold=True, color=CLR_TITLE)
    return p


def _add_sublabel(doc: Document, text: str) -> Any:
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(5)
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.keep_with_next = True
    _set_run_font(p.add_run(text), size_pt=9.0, bold=True, color=CLR_TITLE)
    return p


def _status_color(label_or_code: str) -> RGBColor:
    low = str(label_or_code or "").strip().lower()
    if low in {"healthy", "ok", "normal", "正常", "通过", "健康"}:
        return _rgb(CLR_OK_HEX)
    if low in {"info", "关注", "提示"}:
        return _rgb(CLR_INFO_HEX)
    if low in {"warning", "warn", "告警", "警告"}:
        return _rgb(CLR_WARN_HEX)
    if low in {"critical", "严重", "异常", "故障"}:
        return _rgb(CLR_CRIT_HEX)
    if low in {"failed", "unknown", "失败", "采集失败"}:
        return _rgb(CLR_FAIL_HEX)
    return _rgb(CLR_SKIP_HEX)


def _add_styled_table(
    doc: Document,
    headers: list[str],
    widths_cm: list[float],
    rows: list[list[tuple[str, bool, RGBColor | None, int]]],
    font_size: float = 8.4,
    pad_v: int = 58,
    pad_h: int = 75,
) -> Any:
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    _mark_header_row(tbl.rows[0])
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        _set_cell_bg(cell, HEX_HDR_BG)
        _set_cell_padding(cell, pad_v + 10, pad_v + 10, pad_h, pad_h)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(p.add_run(h), size_pt=font_size, bold=True, color=CLR_TITLE)

    for r_spec in rows:
        row = tbl.add_row()
        _mark_cant_split(row)
        for c_idx, (txt, bold, color, align) in enumerate(r_spec):
            cell = row.cells[c_idx]
            _set_cell_padding(cell, pad_v, pad_v, pad_h, pad_h)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            p = cell.paragraphs[0]
            p.alignment = align
            _set_run_font(p.add_run(txt), size_pt=font_size, bold=bold, color=color or CLR_TEXT)

    _apply_fixed_table_widths(tbl, widths_cm)
    return tbl


def _build_status_bar_chart(stats: dict[str, int]) -> io.BytesIO:
    labels = ["正常", "告警", "严重", "采集失败"]
    vals = [stats.get("healthy", 0), stats.get("warning", 0), stats.get("critical", 0), stats.get("unknown", 0)]
    colors = [CHART_OK, CHART_WARN, CHART_CRIT, CHART_GRAY]

    fig, ax = plt.subplots(figsize=(4.4, 2.55), dpi=180)
    bars = ax.bar(labels, vals, color=colors, width=0.52, edgecolor="none")
    max_v = max(vals) if vals else 0
    for bar, v in zip(bars, vals):
        if v > 0:
            ax.text(bar.get_x() + bar.get_width() / 2, v + max(max_v * 0.03, 0.08), str(v), ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#262626")
    ax.set_ylim(0, max(max_v * 1.28, 1.5))
    ax.yaxis.get_major_locator().set_params(integer=True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#BFBFBF")
    ax.spines["bottom"].set_color("#BFBFBF")
    ax.grid(axis="y", linestyle="-", linewidth=0.4, color="#E5E7EB")
    ax.set_axisbelow(True)
    ax.tick_params(axis="both", labelsize=8.5, colors="#4B5563")
    ax.set_title("图 1  设备健康状态分布（台）", fontsize=9.2, fontweight="bold", color="#1F2937", pad=8)
    fig.tight_layout(pad=0.6)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def _build_category_bar_chart(cat_stats: list[dict[str, Any]]) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(4.4, 2.55), dpi=180)
    if not cat_stats:
        ax.text(0.5, 0.5, "无严重或告警问题", ha="center", va="center", fontsize=9.5, color="#666666")
        ax.axis("off")
    else:
        labels = [c["title"] for c in cat_stats]
        crit = [c["critical"] for c in cat_stats]
        warn = [c["warning"] for c in cat_stats]
        x = range(len(labels))
        b1 = ax.bar(x, crit, width=0.5, color=CHART_CRIT, label="严重")
        b2 = ax.bar(x, warn, width=0.5, bottom=crit, color=CHART_WARN, label="告警")
        # Hide 0-value data labels per spec
        for rect, v in zip(b1, crit):
            if v > 0:
                ax.text(rect.get_x() + rect.get_width() / 2, v / 2, str(v), ha="center", va="center", fontsize=7.5, color="white", fontweight="bold")
        for rect, c_v, w_v in zip(b2, crit, warn):
            if w_v > 0:
                ax.text(rect.get_x() + rect.get_width() / 2, c_v + w_v / 2, str(w_v), ha="center", va="center", fontsize=7.5, color="white", fontweight="bold")
        max_t = max((c + w for c, w in zip(crit, warn)), default=1)
        ax.set_ylim(0, max(max_t * 1.3, 1.5))
        ax.yaxis.get_major_locator().set_params(integer=True)
        ax.set_xticks(list(x))
        ax.set_xticklabels(labels, fontsize=7.8, rotation=20 if len(labels) > 4 else 0, ha="right" if len(labels) > 4 else "center")
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#BFBFBF")
        ax.spines["bottom"].set_color("#BFBFBF")
        ax.grid(axis="y", linestyle="-", linewidth=0.4, color="#E5E7EB")
        ax.set_axisbelow(True)
        ax.tick_params(axis="y", labelsize=8.5, colors="#4B5563")
        ax.legend(frameon=False, fontsize=7.8, loc="upper right", ncol=2)
    ax.set_title("图 2  问题分类统计（项）", fontsize=9.2, fontweight="bold", color="#1F2937", pad=8)
    fig.tight_layout(pad=0.6)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def _write_cover_page(
    doc: Document,
    title: str,
    customer_name: str,
    date_display: str,
    overall_status: str,
    inspector_name: str,
    org_name: str,
    *,
    reviewer_name: str = "",
    show_logo: bool = True,
    page_break_after: bool = True,
) -> None:
    logo_path = get_brand_logo_path() if show_logo else None
    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(72 if logo_path else 110)

    if logo_path and logo_path.is_file():
        try:
            p_logo = doc.add_paragraph()
            p_logo.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_logo.paragraph_format.space_after = Pt(18)
            p_logo.add_run().add_picture(str(logo_path), width=Cm(2.6))
        except Exception:
            pass

    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_after = Pt(10)
    _set_run_font(p_title.add_run(title), size_pt=22, bold=True, color=CLR_TITLE)

    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_after = Pt(48)
    _set_run_font(p_sub.add_run(org_name), size_pt=11, color=CLR_MUTED)

    # Subtle centered rule (no thick color banner)
    p_rule = doc.add_paragraph()
    p_rule.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_rule.paragraph_format.space_after = Pt(40)
    p_rule._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="6" w:space="1" w:color="{HEX_LINE_DK}"/></w:pBdr>')
    )

    # Clean metadata table (date ONLY — no HH:MM:SS, no generated_at footer per delivery spec!)
    meta_rows = [
        ("客户名称", customer_name),
        ("巡检日期", date_display),
        ("总体结论", overall_status),
        ("巡检人员", inspector_name),
    ]
    if reviewer_name:
        meta_rows.append(("复核人员", reviewer_name))
    tbl = doc.add_table(rows=len(meta_rows), cols=2)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl, inner=HEX_LINE, outer=HEX_LINE_DK)
    for i, (k, v) in enumerate(meta_rows):
        row = tbl.rows[i]
        _mark_cant_split(row)
        c0, c1 = row.cells[0], row.cells[1]
        _set_cell_bg(c0, HEX_LABEL_BG)
        _set_cell_padding(c0, 100, 100, 140, 140)
        _set_cell_padding(c1, 100, 100, 140, 140)
        c0.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        c1.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_run_font(c0.paragraphs[0].add_run(k), size_pt=10, bold=True, color=CLR_TITLE)
        _set_run_font(c1.paragraphs[0].add_run(v), size_pt=10, color=CLR_TEXT)
    _apply_fixed_table_widths(tbl, [4.2, 9.2])

    if page_break_after:
        doc.add_page_break()


def _write_kv_table(doc: Document, pairs: list[tuple[tuple[str, str], tuple[str, str]]]) -> Any:
    tbl = doc.add_table(rows=len(pairs), cols=4)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    for i, ((k1, v1), (k2, v2)) in enumerate(pairs):
        row = tbl.rows[i]
        _mark_cant_split(row)
        vals = [(k1, True, HEX_LABEL_BG), (v1 or "-", False, ""), (k2, True, HEX_LABEL_BG), (v2 or "-", False, "")]
        for ci, (txt, is_lbl, bg) in enumerate(vals):
            cell = row.cells[ci]
            if bg:
                _set_cell_bg(cell, bg)
            _set_cell_padding(cell, 52, 52, 75, 75)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            col = CLR_TITLE if is_lbl else (_status_color(txt) if (k2 == "总体结论" and ci == 3) else CLR_TEXT)
            _set_run_font(cell.paragraphs[0].add_run(txt), size_pt=8.2, bold=is_lbl or (k2 == "总体结论" and ci == 3), color=col)
    _apply_fixed_table_widths(tbl, [2.7, 6.1, 2.7, 6.1])
    _keep_rows_together(tbl)
    return tbl


def generate_word_report(analysis: dict[str, Any], output_path: Path) -> Path:
    """Render clean, restrained Word (.docx) strictly driven by analysis['layout'] (pure output)."""
    from app.services.report_layout import normalize_layout

    doc = Document()
    lay = normalize_layout(analysis.get("layout"))
    modules = [m for m in lay["modules"] if m.get("enabled")]

    customer_name = str(analysis.get("customer_name") or "")
    org_name = str(analysis.get("org_name") or "IT 基础设施运维中心")
    title = str(analysis.get("title") or f"{customer_name} 机房设备巡检报告")
    date_display = str(analysis.get("inspection_date_display") or analysis.get("inspection_date") or "")
    inspector_name = str(analysis.get("inspector_name") or "运维工程师")
    reviewer_name = str(analysis.get("reviewer_name") or "")
    overall_status = str(analysis.get("overall_status") or "")
    stats = analysis.get("stats") or {}
    devices = analysis.get("devices") or []
    all_anomalies = analysis.get("anomalies") or []
    active_anomalies = [a for a in all_anomalies if not a.get("ignored")]
    ignored_anomalies = [a for a in all_anomalies if a.get("ignored")]
    info_findings = analysis.get("info_findings") or []
    cat_stats = analysis.get("category_stats") or []
    rec_items = [r for r in (analysis.get("recommendation_items") or []) if not r.get("ignored")]
    if not rec_items and analysis.get("overall_recommendations"):
        rec_items = [{"text": str(t)} for t in analysis["overall_recommendations"] if str(t).strip()]
    matrix_cats = analysis.get("matrix_categories") or []

    _setup_page_and_headers(doc, f"{customer_name}  |  机房设备巡检报告")

    # Pre-number enabled body chapters (excluding cover & toc)
    body_titles: list[tuple[int, str, str]] = []
    chap_no = 0
    for m in modules:
        mid = m["id"]
        if mid in {"cover", "toc"}:
            continue
        chap_no += 1
        body_titles.append((chap_no, mid, m["label"]))
    num_by_id = {mid: num for num, mid, _ in body_titles}

    for m in modules:
        mid = m["id"]
        opts = m.get("options") or {}

        if mid == "cover":
            _write_cover_page(
                doc, title, customer_name, date_display, overall_status, inspector_name, org_name,
                reviewer_name=reviewer_name,
                show_logo=bool(opts.get("show_logo", True)),
                page_break_after=bool(opts.get("page_break_after", True)),
            )

        elif mid == "toc":
            if body_titles:
                _add_h1(doc, "目录")
                for num, _id, lbl in body_titles:
                    p = doc.add_paragraph()
                    p.paragraph_format.space_before = Pt(3)
                    p.paragraph_format.space_after = Pt(4)
                    p.paragraph_format.left_indent = Cm(0.4)
                    _set_run_font(p.add_run(f"{num}.  {lbl}"), size_pt=10.5, color=CLR_TEXT)
                if opts.get("page_break_after", True):
                    doc.add_page_break()

        elif mid == "overview":
            _add_h1(doc, f"{num_by_id[mid]}. 巡检概览")
            paras = analysis.get("overview_paragraphs") or [str(analysis.get("executive_summary") or "")]
            for para in paras:
                if not str(para).strip():
                    continue
                p = doc.add_paragraph()
                p.paragraph_format.space_after = Pt(4)
                p.paragraph_format.line_spacing = 1.35
                _set_run_font(p.add_run(str(para).strip()), size_pt=9.5, color=CLR_TEXT)
            if opts.get("show_kpi_table", True):
                _add_styled_table(
                    doc,
                    ["设备总数", "正常", "告警", "严重", "采集失败", "严重问题数", "告警问题数"],
                    [2.51, 2.51, 2.51, 2.51, 2.51, 2.52, 2.53],
                    [[
                        (str(stats.get("total", 0)), True, CLR_TITLE, WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("healthy", 0)), True, _rgb(CLR_OK_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("warning", 0)), True, _rgb(CLR_WARN_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("critical", 0)), True, _rgb(CLR_CRIT_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("unknown", 0)), True, _rgb(CLR_FAIL_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("critical_issues", 0)), True, _rgb(CLR_CRIT_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(stats.get("warning_issues", 0)), True, _rgb(CLR_WARN_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                    ]],
                    font_size=9.0,
                    pad_v=70,
                )

        elif mid == "charts":
            show_c1 = bool(opts.get("show_status_chart", True))
            show_c2 = bool(opts.get("show_category_chart", True))
            if show_c1 or show_c2:
                _add_h1(doc, f"{num_by_id[mid]}. 统计图表")
                if show_c1 and show_c2:
                    c_tbl = doc.add_table(rows=1, cols=2)
                    c_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
                    _set_table_borderless(c_tbl)
                    c0, c1 = c_tbl.rows[0].cells[0], c_tbl.rows[0].cells[1]
                    c0.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    c1.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    c0.paragraphs[0].add_run().add_picture(_build_status_bar_chart(stats), width=Cm(8.6))
                    c1.paragraphs[0].add_run().add_picture(_build_category_bar_chart(cat_stats), width=Cm(8.6))
                    _apply_fixed_table_widths(c_tbl, [8.8, 8.8])
                else:
                    buf = _build_status_bar_chart(stats) if show_c1 else _build_category_bar_chart(cat_stats)
                    p = doc.add_paragraph()
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p.add_run().add_picture(buf, width=Cm(11.5))

        elif mid == "device_list":
            _add_h1(doc, f"{num_by_id[mid]}. 设备列表")
            scope = opts.get("scope", "all")
            target_devs = [d for d in devices if d.get("health_status") != "healthy"] if scope == "anomalies_only" else devices
            if not target_devs:
                p = doc.add_paragraph()
                _set_run_font(p.add_run("无符合条件的设备。"), size_pt=9.2, color=CLR_MUTED)
            else:
                col_defs: list[tuple[str, float, Any]] = [
                    ("序号", 1.1, lambda i, d: (str(i), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER)),
                    ("设备名称", 3.3, lambda i, d: (str(d.get("device_name") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)),
                    ("管理 IP", 2.7, lambda i, d: (str(d.get("ip") or d.get("bmc_ip") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)),
                    ("类型", 1.9, lambda i, d: (str(d.get("device_type_label") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER)),
                ]
                if opts.get("show_location"):
                    col_defs.append(("位置/分组", 2.4, lambda i, d: (str(d.get("location") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)))
                if opts.get("show_model", True):
                    col_defs.append(("型号", 3.0, lambda i, d: (str(d.get("model") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)))
                if opts.get("show_serial", True):
                    col_defs.append(("序列号", 3.5, lambda i, d: (str(d.get("serial_number") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)))
                if opts.get("show_status", True):
                    def _st_cell(_i: int, d: dict[str, Any]):
                        sl = "正常" if d.get("health_status") == "healthy" else "异常"
                        return (sl, True, _status_color(sl), WD_ALIGN_PARAGRAPH.CENTER)
                    col_defs.append(("状态", 1.5, _st_cell))
                sum_w = sum(c[1] for c in col_defs)
                widths = [round(c[1] / sum_w * CONTENT_WIDTH_CM, 2) for c in col_defs]
                dev_rows = [[c[2](idx, d) for c in col_defs] for idx, d in enumerate(target_devs, start=1)]
                _add_styled_table(doc, [c[0] for c in col_defs], widths, dev_rows, font_size=8.1)

        elif mid == "anomalies":
            _add_h1(doc, f"{num_by_id[mid]}. 告警列表")
            if not active_anomalies:
                p = doc.add_paragraph()
                _set_run_font(p.add_run("本次巡检未发现活跃的严重或告警级别问题。"), size_pt=9.2, color=_rgb(CLR_OK_HEX))
            else:
                a_rows = []
                for idx, a in enumerate(active_anomalies[:120], start=1):
                    sev_lbl = str(a.get("severity_label") or "告警")
                    a_rows.append([
                        (str(idx), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (sev_lbl, True, _status_color(sev_lbl), WD_ALIGN_PARAGRAPH.CENTER),
                        (f"{a.get('device_name', '-')}\n{a.get('ip', '-')}", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(a.get("category_title") or a.get("item") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (str(a.get("component") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(a.get("detail") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(a.get("suggestion") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ])
                _add_styled_table(
                    doc,
                    ["序号", "级别", "设备 / IP", "巡检项", "部件", "问题描述", "处理建议"],
                    [0.95, 1.1, 2.65, 1.75, 2.0, 4.75, 4.4],
                    a_rows,
                    font_size=7.9,
                    pad_v=48,
                    pad_h=60,
                )

            if opts.get("show_category_stats", True) and cat_stats:
                _add_sublabel(doc, "问题分类统计")
                c_rows = [
                    [
                        (str(c["title"]), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(c["critical"]), c["critical"] > 0, _rgb(CLR_CRIT_HEX) if c["critical"] > 0 else CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (str(c["warning"]), c["warning"] > 0, _rgb(CLR_WARN_HEX) if c["warning"] > 0 else CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (str(c["total"]), True, CLR_TITLE, WD_ALIGN_PARAGRAPH.CENTER),
                    ]
                    for c in cat_stats
                ]
                _add_styled_table(doc, ["巡检项", "严重", "告警", "合计"], [6.8, 3.6, 3.6, 3.6], c_rows, font_size=8.4)

            if opts.get("show_info_findings", True) and info_findings:
                _add_sublabel(doc, "需关注的历史日志 / 提示项（当前整机健康 OK，不计入异常统计）")
                i_rows = []
                for idx, f in enumerate(info_findings[:60], start=1):
                    i_rows.append([
                        (str(idx), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        ("关注", True, _rgb(CLR_INFO_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (f"{f.get('device_name', '-')}\n{f.get('ip', '-')}", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(f.get("category_title") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (str(f.get("component") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(f.get("detail") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(f.get("suggestion") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ])
                _add_styled_table(
                    doc,
                    ["序号", "级别", "设备 / IP", "巡检项", "部件", "事件说明", "建议"],
                    [0.95, 1.1, 2.65, 1.75, 2.0, 4.75, 4.4],
                    i_rows,
                    font_size=7.9,
                    pad_v=48,
                    pad_h=60,
                )

            if opts.get("show_ignored", "appendix") == "appendix" and ignored_anomalies:
                _add_sublabel(doc, "已确认忽略 / 误报项说明（不计入异常统计）")
                ig_rows = []
                for idx, a in enumerate(ignored_anomalies, start=1):
                    t_lbl = "误报" if a.get("ignore_type") == "false_positive" else "已忽略"
                    ig_rows.append([
                        (str(idx), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                        (t_lbl, True, _rgb(CLR_INFO_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                        (str(a.get("severity_label") or "告警"), False, CLR_MUTED, WD_ALIGN_PARAGRAPH.CENTER),
                        (f"{a.get('device_name', '-')}\n{a.get('ip', '-')}", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(a.get("detail") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(a.get("ignore_reason") or "人工确认豁免"), False, CLR_MUTED, WD_ALIGN_PARAGRAPH.LEFT),
                    ])
                _add_styled_table(
                    doc,
                    ["序号", "标记类型", "原级别", "设备 / IP", "告警内容", "忽略原因说明"],
                    [0.95, 1.45, 1.25, 2.75, 6.2, 5.0],
                    ig_rows,
                    font_size=7.9,
                    pad_v=46,
                    pad_h=55,
                )

        elif mid == "recommendations":
            _add_h1(doc, f"{num_by_id[mid]}. 处理意见")
            if not rec_items:
                p = doc.add_paragraph()
                _set_run_font(p.add_run("各设备运行状态平稳，建议保持常规巡检周期并持续跟踪硬件健康与固件版本。"), size_pt=9.2, color=CLR_TEXT)
            else:
                for idx, r in enumerate(rec_items, start=1):
                    p = doc.add_paragraph()
                    p.paragraph_format.space_after = Pt(4)
                    p.paragraph_format.line_spacing = 1.35
                    _set_run_font(p.add_run(f"{idx}. {r.get('text', '')}"), size_pt=9.3, color=CLR_TEXT)

        elif mid == "device_details":
            _add_h1(doc, f"{num_by_id[mid]}. 设备详细信息")
            scope = opts.get("scope", "all")
            target_devs = [d for d in devices if d.get("health_status") != "healthy"] if scope == "anomalies_only" else devices
            any_dev_table = any(opts.get(k, True) for k in ("show_hw_table", "show_pools", "show_drives", "show_check_items"))
            if any_dev_table:
                if not target_devs:
                    p = doc.add_paragraph()
                    _set_run_font(p.add_run("当前筛选条件下无设备明细。"), size_pt=9.2, color=CLR_MUTED)
                for idx, d in enumerate(target_devs, start=1):
                    if idx > 1 and opts.get("page_break_per_device"):
                        doc.add_page_break()
                    hw = d.get("hardware_info") or {}
                    list_st = "正常" if d.get("health_status") == "healthy" else "异常"
                    _add_h2(doc, f"{num_by_id[mid]}.{idx} {d.get('device_name') or '-'}（{d.get('ip') or d.get('bmc_ip') or '-'}）— {list_st}")

                    if opts.get("show_hw_table", True):
                        _add_sublabel(doc, "基本与硬件配置")
                        vendor_model = f"{d.get('vendor', '')} {d.get('model', '')}".strip() or "-"
                        _write_kv_table(doc, [
                            (("设备名称", str(d.get("device_name") or "-")), ("管理 IP", str(d.get("ip") or d.get("bmc_ip") or "-"))),
                            (("设备类型", str(d.get("device_type_label") or "-")), ("总体结论", str(d.get("health_label") or "未知"))),
                            (("厂商 / 型号", vendor_model), ("序列号 / 服务编号", str(d.get("serial_number") or "-"))),
                            (("机房位置", str(d.get("location") or "-")), ("主机名", str(hw.get("hostname") or "-"))),
                            (("BIOS 版本", str(hw.get("bios_version") or "-")), ("BMC 固件", str(hw.get("bmc_version") or "-"))),
                            (("电源状态", str(hw.get("power_state") or "-")), ("功耗", str(hw.get("power_watts") or "-"))),
                            (("CPU 配置", str(hw.get("cpu_summary") or "-")), ("内存容量", str(hw.get("memory_summary") or "-"))),
                            (("RAID 卡型号", str(hw.get("raid_summary") or "-")), ("磁盘汇总", str(hw.get("disk_summary") or "-"))),
                        ])

                    pools = d.get("pools") or []
                    if opts.get("show_pools", True) and pools:
                        _add_sublabel(doc, "存储池 / RAID 组明细")
                        pl_rows = [
                            [
                                (str(pl.get("name") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                (str(pl.get("raid") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("total") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("used") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("free") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("used_pct") or "-"), False, _status_color(pl.get("status", "")), WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("sub_or_drr") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(pl.get("status") or "-"), False, _status_color(pl.get("status", "")), WD_ALIGN_PARAGRAPH.CENTER),
                            ]
                            for pl in pools
                        ]
                        _add_styled_table(
                            doc,
                            ["池 / RAID 组名称", "类型 / RAID", "总容量", "已用", "剩余", "使用率", "订阅/缩减比", "状态"],
                            [3.6, 2.0, 2.0, 2.0, 2.0, 1.8, 2.5, 1.7],
                            pl_rows,
                            font_size=7.9,
                            pad_v=42,
                            pad_h=50,
                        )

                    drives = d.get("drives") or []
                    if opts.get("show_drives", True) and drives:
                        _add_sublabel(doc, "硬盘列表")
                        dr_rows = [
                            [
                                (str(dr.get("name") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                (str(dr.get("media_proto") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(dr.get("capacity") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(dr.get("model_sn") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                (str(dr.get("status") or "-"), False, _status_color(dr.get("status", "")), WD_ALIGN_PARAGRAPH.CENTER),
                                (str(dr.get("predicted") or "-"), False, _rgb(CLR_CRIT_HEX) if dr.get("predicted") == "是" else CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                                (str(dr.get("ssd_health") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                            ]
                            for dr in drives
                        ]
                        _add_styled_table(
                            doc,
                            ["槽位 / 名称", "类型", "容量", "型号 / 序列号", "状态", "预故障", "SSD 健康度"],
                            [2.6, 2.1, 1.8, 5.5, 1.7, 1.7, 2.2],
                            dr_rows,
                            font_size=7.9,
                            pad_v=42,
                            pad_h=55,
                        )

                    if opts.get("show_check_items", True):
                        _add_sublabel(doc, "巡检内容与结果")
                        check_items = d.get("check_items") or []
                        if d.get("run_status") in {"failed", "skipped"} and not check_items:
                            _add_styled_table(
                                doc,
                                ["结果", "异常原因与处理建议"],
                                [2.2, 15.4],
                                [[
                                    ("采集失败", True, _rgb(CLR_FAIL_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                                    (f"原因：{d.get('run_error') or '未能完成有效采集'}\n处理建议：检查管理网连通性、443/623/22 端口、账号密码及带外服务状态。", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                ]],
                                font_size=8.1,
                            )
                        else:
                            ci_rows = []
                            for ci in check_items:
                                detail = str(ci.get("issue_text") or "-")
                                if ci.get("suggest_text") and ci["suggest_text"] != "-":
                                    detail = f"{detail}\n处理建议：{ci['suggest_text']}"
                                st_lbl = str(ci.get("status_label") or "-")
                                ci_rows.append([
                                    (str(ci.get("title") or "-"), False, CLR_TITLE, WD_ALIGN_PARAGRAPH.LEFT),
                                    (str(ci.get("content") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                    (st_lbl, True, _status_color(st_lbl), WD_ALIGN_PARAGRAPH.CENTER),
                                    (detail, False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                                ])
                            if ci_rows:
                                _add_styled_table(
                                    doc,
                                    ["巡检项", "巡检内容", "结果", "异常说明与处理建议"],
                                    [2.5, 4.7, 1.5, 8.9],
                                    ci_rows,
                                    font_size=8.0,
                                    pad_v=46,
                                    pad_h=60,
                                )

            if opts.get("show_matrix", True) and matrix_cats and devices:
                _add_sublabel(doc, "巡检项状态矩阵")
                ip_col_w = 3.0
                col_w = (CONTENT_WIDTH_CM - ip_col_w) / len(matrix_cats)
                headers = ["管理 IP", *[c["title"] for c in matrix_cats]]
                widths = [ip_col_w, *[col_w for _ in matrix_cats]]
                m_rows = []
                for d in devices:
                    st_map = {ci["key"]: ci["status_label"] for ci in (d.get("check_items") or [])}
                    row_cells = [(str(d.get("ip") or d.get("bmc_ip") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT)]
                    for c in matrix_cats:
                        val = st_map.get(c["key"], "-")
                        row_cells.append((val, val in {"严重", "告警", "失败"}, _status_color(val), WD_ALIGN_PARAGRAPH.CENTER))
                    m_rows.append(row_cells)
                _add_styled_table(doc, headers, widths, m_rows, font_size=7.9, pad_v=45, pad_h=45)

            failed_devs = [d for d in devices if d.get("run_status") in {"failed", "skipped"}]
            if opts.get("show_failed", True) and failed_devs:
                _add_sublabel(doc, "采集失败明细")
                f_rows = [
                    [
                        (f"{d.get('device_name', '-')} ({d.get('ip') or d.get('bmc_ip') or '-'})", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                        (str(d.get("run_error") or d.get("summary") or "未能完成数据采集"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ]
                    for d in failed_devs
                ]
                _add_styled_table(doc, ["设备", "失败原因"], [5.8, 11.8], f_rows, font_size=8.2)

    # 落款（交付版不显示底部归档/合并尾注）
    sign_rule = doc.add_paragraph()
    sign_rule.paragraph_format.space_before = Pt(20)
    sign_rule.paragraph_format.space_after = Pt(8)
    sign_rule._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="4" w:space="1" w:color="{HEX_LINE}"/></w:pBdr>')
    )
    sign_p = doc.add_paragraph()
    sign_p.paragraph_format.space_after = Pt(4)
    sign_date = str(analysis.get("inspection_date") or "")
    ins_txt = inspector_name if inspector_name else "________________"
    rev_txt = reviewer_name if reviewer_name else "________________"
    _set_run_font(sign_p.add_run(f"巡检人：{ins_txt}　复核人：{rev_txt}　日期：{sign_date}"), size_pt=9.5, color=CLR_TEXT)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


_TYPE_ORDER = ["server", "storage", "switch", "virtualization", "other"]
_TYPE_CN = {
    "server": "服务器",
    "storage": "存储设备",
    "switch": "交换机",
    "virtualization": "虚拟化/超融合",
    "other": "其他设备",
}

_MANUAL_CHECKLIST_BY_TYPE: dict[str, list[tuple[str, str]]] = {
    "server": [
        ("整机健康状态", "带外管理界面整机状态指示与健康汇总检查"),
        ("电源模块与冗余", "PSU 在位状态、供电输入及冗余是否正常"),
        ("风扇与散热转速", "各风扇模块运行状态及转速是否处于正常区间"),
        ("温度传感器", "进风口、CPU 及主板关键部位温度是否无超阈值告警"),
        ("CPU 运行状态", "处理器在位、核心数及健康状态检查"),
        ("内存条(DIMM)健康", "内存条容量、在位状态及 ECC 报错检查"),
        ("RAID 控制器与缓存电池", "阵列卡状态、温度及 BBU/超级电容状态检查"),
        ("物理硬盘与 SMART 状态", "硬盘在位、预测故障标志及介质错误检查"),
        ("网卡与链路状态", "物理网卡健康及管理/业务网口 Link 状态检查"),
        ("BIOS / BMC 固件版本", "固件版本核对及异常重启记录检查"),
        ("系统事件日志(SEL)", "近期硬件故障、告警与事件日志核查"),
        ("带外管理口连通性", "HDM / iDRAC / iLO / iBMC 地址与远程控制访问检查"),
    ],
    "storage": [
        ("系统整机健康状态", "存储阵列整体运行状态与双控冗余状态检查"),
        ("控制器节点状态", "各控制器健康状态、CPU/内存负载及心跳检查"),
        ("硬盘框与背板状态", "扩展框/机框在位、链路及健康指示灯检查"),
        ("物理硬盘状态与热备盘", "物理盘在线状态、坏块/预测故障及热备盘状态检查"),
        ("存储池 / CPG 容量", "存储池可用容量、分配率及水位告警检查"),
        ("逻辑卷 / LUN / VLUN 状态", "卷映射状态、主机连接一致性及性能异常检查"),
        ("前端 / 后端端口与链路", "FC / iSCSI / 以太网端口状态与误码统计检查"),
        ("电源模块与 BBU 电池", "电源冗余、后备电池电量及健康状态检查"),
        ("环境温度与风扇", "控制器与硬盘框温度传感器、风扇状态检查"),
        ("当前活动告警与事件日志", "未消除告警、历史关键事件及 coredump 检查"),
        ("远程复制 / 高可用状态", "复制链路、双活/容灾同步状态检查（如有）"),
        ("微码版本与许可授权", "存储微码版本及各项软件 License 有效性检查"),
    ],
    "switch": [
        ("整机健康与运行时间", "交换机运行状态、系统版本及连续运行时长检查"),
        ("主控板 / 线卡硬件状态", "板卡在位、硬件状态及指示灯检查"),
        ("CPU 利用率", "主控及转发 CPU 负载是否处于正常范围"),
        ("内存利用率", "内存占用率及是否存在异常增长"),
        ("电源模块与冗余", "电源在位状态、输出电压及双电冗余检查"),
        ("风扇状态与环境温度", "风扇运行状态及设备各温度检测点读数检查"),
        ("物理端口状态与错误包", "上联及核心端口 UP/DOWN 状态、错包/丢包计数检查"),
        ("光模块收发光功率与告警", "SFP/QSFP 光模块温度及收发光功率是否正常"),
        ("STP 生成树状态", "生成树根桥位置及端口阻塞/震荡状态检查"),
        ("堆叠 / VLT / IRF / Fabric 状态", "堆叠成员、双活链路或光纤级联健康检查（如有）"),
        ("Zone 配置状态", "光纤交换机 Zone 配置有效性核对（如有）"),
        ("活动告警与系统日志", "近期级别较高日志、Trap 及 errdump 告警检查"),
        ("时间同步状态", "系统时钟及 NTP 同步偏差检查"),
    ],
    "virtualization": [
        ("管理平台版本与集群状态", "vCenter / CAS / VxRail 平台版本及集群健康检查"),
        ("计算节点主机运行状态", "ESXi / CVK 等各宿主机在线及 HA 状态检查"),
        ("CPU 与内存使用率", "集群及单主机资源负载与预留余量检查"),
        ("本地 / 共享存储池容量", "Datastore / 共享存储容量水位及挂载状态检查"),
        ("vSAN / OCFS2 集群健康", "分布式存储或集群文件系统同步状态检查（如有）"),
        ("物理网卡与丢包统计", "宿主机上联网卡链路状态、速率及错包检查"),
        ("核心管理服务状态", "关键服务进程运行状态及僵尸进程检查"),
        ("虚拟机运行清单与工具状态", "业务虚拟机运行状态及 VMware/CAS Tools 检查"),
        ("硬件传感器状态", "宿主机温度、风扇、电源及磁盘传感器检查"),
        ("时间同步与证书有效期", "NTP 同步状态及 SSL 证书到期时间核查"),
        ("近期错误日志", "平台告警及系统内核错误日志核查"),
    ],
    "other": [
        ("设备运行状态与在线性", "设备加电运行及管理接口响应检查"),
        ("电源与散热状态", "电源模块、风扇及温度状态检查"),
        ("硬件指示灯与外观检查", "机箱面板告警灯与线缆连接检查"),
        ("基础性能负载", "CPU / 内存 / 存储使用率处于合理范围"),
        ("业务 / 管理连通性", "核心业务及管理端口连通性检查"),
        ("近期告警与日志", "无未处理的严重告警或异常报错"),
    ],
}


def generate_manual_template_report(
    customer_name: str,
    devices: list[dict[str, Any]],
    *,
    org_name: str = "IT 基础设施运维中心",
    inspector_name: str = "运维工程师",
    inspection_date: str = "",
    report_title: str = "",
    template_path: Path | None = None,
) -> bytes:
    """Build a ready-to-edit manual inspection Word (.docx) using the clean restrained layout."""
    from datetime import datetime

    date_str = inspection_date.strip() or datetime.now().strftime("%Y-%m-%d")
    title = report_title.strip() or f"{customer_name} 机房设备巡检报告"

    type_counts: dict[str, int] = {}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for d in devices:
        dt = str(d.get("device_type") or "other")
        if dt not in _TYPE_CN:
            dt = "other"
        grouped.setdefault(dt, []).append(d)
        lbl = _TYPE_CN[dt]
        type_counts[lbl] = type_counts.get(lbl, 0) + 1

    total = len(devices)
    stats = {"total": total, "healthy": total, "warning": 0, "critical": 0, "unknown": 0}
    breakdown = "、".join(f"{k} {v} 台" for k, v in type_counts.items())
    exec_sum = (
        f"本次于 {date_str} 对「{customer_name}」机房的 {total} 台设备（{breakdown}）开展了例行巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"
        if total
        else f"本次于 {date_str} 对「{customer_name}」机房设备开展了例行巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"
    )

    doc = Document()
    _setup_page_and_headers(doc, f"{customer_name}  |  机房设备巡检报告")
    _write_cover_page(doc, title, customer_name, date_str, "运行正常", inspector_name, org_name)

    _add_h1(doc, "1. 巡检概况")
    p = doc.add_paragraph()
    p.paragraph_format.line_spacing = 1.35
    _set_run_font(p.add_run(exec_sum), size_pt=9.5, color=CLR_TEXT)
    _add_styled_table(
        doc,
        ["设备总数", "正常", "告警", "严重", "采集失败", "严重问题数", "告警问题数"],
        [2.51, 2.51, 2.51, 2.51, 2.51, 2.52, 2.53],
        [[
            (str(total), True, CLR_TITLE, WD_ALIGN_PARAGRAPH.CENTER),
            (str(total), True, _rgb(CLR_OK_HEX), WD_ALIGN_PARAGRAPH.CENTER),
            ("0", True, _rgb(CLR_WARN_HEX), WD_ALIGN_PARAGRAPH.CENTER),
            ("0", True, _rgb(CLR_CRIT_HEX), WD_ALIGN_PARAGRAPH.CENTER),
            ("0", True, _rgb(CLR_FAIL_HEX), WD_ALIGN_PARAGRAPH.CENTER),
            ("0", True, _rgb(CLR_CRIT_HEX), WD_ALIGN_PARAGRAPH.CENTER),
            ("0", True, _rgb(CLR_WARN_HEX), WD_ALIGN_PARAGRAPH.CENTER),
        ]],
        font_size=9.0,
    )

    chart_sp = doc.add_paragraph()
    chart_sp.paragraph_format.space_before = Pt(6)
    c_tbl = doc.add_table(rows=1, cols=2)
    c_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borderless(c_tbl)
    c_tbl.rows[0].cells[0].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    c_tbl.rows[0].cells[1].paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    c_tbl.rows[0].cells[0].paragraphs[0].add_run().add_picture(_build_status_bar_chart(stats), width=Cm(8.6))
    c_tbl.rows[0].cells[1].paragraphs[0].add_run().add_picture(_build_category_bar_chart([]), width=Cm(8.6))
    _apply_fixed_table_widths(c_tbl, [8.8, 8.8])

    _add_h1(doc, "2. 设备清单")
    tbl = doc.add_table(rows=1, cols=7)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    _mark_header_row(tbl.rows[0])
    dl_headers = ["序号", "设备名称", "BMC / 管理 IP", "类型", "型号", "序列号", "状态"]
    dl_widths = [1.1, 3.3, 2.7, 1.9, 3.2, 3.9, 1.5]
    for i, h in enumerate(dl_headers):
        cell = tbl.rows[0].cells[i]
        _set_cell_bg(cell, HEX_HDR_BG)
        _set_cell_padding(cell, 65, 65, 70, 70)
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=8.3, bold=True, color=CLR_TITLE)
    if not devices:
        row = tbl.add_row()
        merged = row.cells[0].merge(row.cells[-1])
        merged.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(merged.paragraphs[0].add_run("当前客户暂未录入设备，可在此手工补充。"), size_pt=8.5, color=CLR_MUTED)
    else:
        seq = 0
        for dt in _TYPE_ORDER:
            items = grouped.get(dt)
            if not items:
                continue
            items_sorted = sorted(items, key=lambda x: str(x.get("name") or ""))
            cat_row = tbl.add_row()
            _mark_cant_split(cat_row)
            merged = cat_row.cells[0].merge(cat_row.cells[-1])
            _set_cell_bg(merged, HEX_LABEL_BG)
            _set_cell_padding(merged, 48, 48, 75, 75)
            _set_run_font(merged.paragraphs[0].add_run(f"{_TYPE_CN[dt]}（共 {len(items_sorted)} 台）"), size_pt=8.4, bold=True, color=CLR_TITLE)
            for d in items_sorted:
                seq += 1
                row = tbl.add_row()
                _mark_cant_split(row)
                addr = str(d.get("bmc_ip") or d.get("ip") or "").strip() or "-"
                vals = [
                    (str(seq), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                    (str(d.get("name") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    (addr, False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    (_TYPE_CN[dt], False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                    (str(d.get("model") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    (str(d.get("serial_number") or "-"), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ("正常", True, _rgb(CLR_OK_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                ]
                for ci, (txt, bld, clr, aln) in enumerate(vals):
                    c = row.cells[ci]
                    _set_cell_padding(c, 50, 50, 70, 70)
                    c.paragraphs[0].alignment = aln
                    _set_run_font(c.paragraphs[0].add_run(txt), size_pt=8.2, bold=bld, color=clr)
    _apply_fixed_table_widths(tbl, dl_widths)

    _add_h1(doc, "3. 问题汇总与处理建议")
    _add_styled_table(
        doc,
        ["序号", "级别", "设备 / IP", "巡检项", "部件", "问题描述", "处理建议"],
        [0.95, 1.1, 2.65, 1.75, 2.0, 4.75, 4.4],
        [[("", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT) for _ in range(7)] for _ in range(3)],
        font_size=8.2,
        pad_v=110,
    )

    _add_h1(doc, "4. 维护与处理建议")
    p_rec = doc.add_paragraph()
    _set_run_font(p_rec.add_run("各设备运行状态正常，建议保持常规巡检周期并持续关注硬件健康与固件版本。"), size_pt=9.2, color=CLR_TEXT)

    _add_h1(doc, "5. 设备巡检明细")
    active_types = [dt for dt in _TYPE_ORDER if grouped.get(dt)] or ["server", "storage", "switch"]
    for sec_idx, dt in enumerate(active_types, start=1):
        dev_list = sorted(grouped.get(dt, []), key=lambda x: str(x.get("name") or ""))
        checklist = _MANUAL_CHECKLIST_BY_TYPE.get(dt, _MANUAL_CHECKLIST_BY_TYPE["other"])
        cnt_txt = f"（共 {len(dev_list)} 台）" if dev_list else ""
        _add_h2(doc, f"5.{sec_idx} {_TYPE_CN[dt]}{cnt_txt}")
        if not dev_list:
            rows = [
                [
                    (str(i), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                    (nm, True, CLR_TITLE, WD_ALIGN_PARAGRAPH.LEFT),
                    (desc, False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ("正常", True, _rgb(CLR_OK_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                    ("", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                ]
                for i, (nm, desc) in enumerate(checklist, start=1)
            ]
            _add_styled_table(doc, ["序号", "巡检项", "检查内容", "巡检结果", "备注"], [1.0, 3.6, 7.5, 1.7, 3.8], rows, font_size=8.1, pad_v=40)
            continue
        for dev_idx, d in enumerate(dev_list, start=1):
            d_addr = str(d.get("bmc_ip") or d.get("ip") or "").strip() or "待填写"
            _add_sublabel(doc, f"5.{sec_idx}.{dev_idx} {d.get('name') or '-'}（{d_addr}）")
            mp = doc.add_paragraph()
            mp.paragraph_format.space_after = Pt(2)
            mp.paragraph_format.keep_with_next = True
            _set_run_font(
                mp.add_run(f"厂家：{d.get('vendor') or '-'}  |  型号：{d.get('model') or '-'}  |  序列号：{d.get('serial_number') or '-'}  |  位置：{d.get('location') or '-'}"),
                size_pt=8.1,
                color=CLR_MUTED,
            )
            rows = [
                [
                    (str(i), False, CLR_TEXT, WD_ALIGN_PARAGRAPH.CENTER),
                    (nm, True, CLR_TITLE, WD_ALIGN_PARAGRAPH.LEFT),
                    (desc, False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                    ("正常", True, _rgb(CLR_OK_HEX), WD_ALIGN_PARAGRAPH.CENTER),
                    ("", False, CLR_TEXT, WD_ALIGN_PARAGRAPH.LEFT),
                ]
                for i, (nm, desc) in enumerate(checklist, start=1)
            ]
            _add_styled_table(doc, ["序号", "巡检项", "检查内容", "巡检结果", "备注"], [1.0, 3.6, 7.5, 1.7, 3.8], rows, font_size=8.1, pad_v=40)

    sign_rule = doc.add_paragraph()
    sign_rule.paragraph_format.space_before = Pt(20)
    sign_rule.paragraph_format.space_after = Pt(8)
    sign_rule._p.get_or_add_pPr().append(
        parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="4" w:space="1" w:color="{HEX_LINE}"/></w:pBdr>')
    )
    sign_p = doc.add_paragraph()
    _set_run_font(sign_p.add_run(f"巡检人：________________　复核人：________________　日期：{date_str}"), size_pt=9.5, color=CLR_TEXT)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
