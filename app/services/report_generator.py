"""Word (.docx) inspection report template generator and filler with embedded charts."""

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
from docx.shared import Cm, Inches, Pt, RGBColor

from app.config import BASE_DIR, WORD_TEMPLATE_FILE


def _configure_chart_fonts() -> None:
    """Register bundled CJK fonts (for headless Linux) and configure cross-platform fallbacks."""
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

COLOR_PRIMARY = RGBColor(0x1E, 0x3A, 0x5F)
COLOR_ACCENT = RGBColor(0x25, 0x63, 0xEB)
COLOR_MUTED = RGBColor(0x64, 0x74, 0x8B)
COLOR_TEXT = RGBColor(0x1F, 0x29, 0x37)
HEX_PRIMARY = "1E3A5F"
HEX_STRIPE = "F8FAFC"
HEX_BORDER = "CBD5E1"

STATUS_BADGE_COLORS = {
    "healthy": ("DCFCE7", "166534"),
    "warning": ("FEF3C7", "92400E"),
    "critical": ("FEE2E2", "991B1B"),
    "unknown": ("E2E8F0", "475569"),
}


def _set_run_font(run: Any, name: str = "Microsoft YaHei", size_pt: float = 10.5, bold: bool = False, color: RGBColor | None = None) -> None:
    run.font.name = name
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:eastAsia"), name)
    rfonts.set(qn("w:ascii"), name)
    rfonts.set(qn("w:hAnsi"), name)
    run.font.size = Pt(size_pt)
    run.bold = bold
    if color is not None:
        run.font.color.rgb = color


def _set_cell_bg(cell: Any, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:shd")):
        tcPr.remove(old)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def _set_table_borders(table: Any, color: str = HEX_BORDER) -> None:
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="single" w:sz="6" w:space="0" w:color="{HEX_PRIMARY}"/>'
        f'  <w:left w:val="none"/>'
        f'  <w:right w:val="none"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def _set_cell_padding(cell: Any, top: int = 80, bottom: int = 80, left: int = 110, right: int = 110) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _replace_in_paragraph(paragraph: Any, mapping: dict[str, str]) -> None:
    """Replace placeholders even when Microsoft Word split {{key}} across multiple runs."""
    full_text = "".join(r.text for r in paragraph.runs)
    if not full_text or "{{" not in full_text:
        return
    updated = full_text
    changed = False
    for key, val in mapping.items():
        token = "{{" + key + "}}"
        if token in updated:
            updated = updated.replace(token, val)
            changed = True
    if not changed:
        return
    # Preserve first run's style, consolidate text cleanly
    first_run = paragraph.runs[0]
    for r in paragraph.runs[1:]:
        r.text = ""
    first_run.text = updated


def _insert_paragraph_after(anchor_p: Any, text: str = "") -> Any:
    new_p = OxmlElement("w:p")
    anchor_p._p.addnext(new_p)
    from docx.text.paragraph import Paragraph
    p = Paragraph(new_p, anchor_p._parent)
    if text:
        run = p.add_run(text)
        _set_run_font(run, size_pt=10, color=COLOR_TEXT)
    return p


def _insert_element_after(anchor_el: Any, new_el: Any) -> None:
    anchor_el.addnext(new_el)


def _build_health_chart(stats: dict[str, int]) -> io.BytesIO:
    labels = ["正常", "警告", "严重", "未知"]
    values = [stats.get("healthy", 0), stats.get("warning", 0), stats.get("critical", 0), stats.get("unknown", 0)]
    colors = ["#16A34A", "#D97706", "#DC2626", "#94A3B8"]

    # Keep only non-zero slices for cleaner pie chart
    nz = [(l, v, c) for l, v, c in zip(labels, values, colors) if v > 0]
    fig, ax = plt.subplots(figsize=(5.2, 3.0), dpi=160)
    if not nz:
        ax.text(0.5, 0.5, "暂无数据", ha="center", va="center", fontsize=12)
        ax.axis("off")
    else:
        wedges, texts, autotexts = ax.pie(
            [x[1] for x in nz],
            labels=[f"{x[0]} ({x[1]}台)" for x in nz],
            colors=[x[2] for x in nz],
            autopct="%1.1f%%",
            startangle=130,
            wedgeprops={"width": 0.45, "edgecolor": "white", "linewidth": 2},
            textprops={"fontsize": 9.5, "color": "#1F2937"},
        )
        for t in autotexts:
            t.set_fontsize(8.5)
            t.set_color("#FFFFFF")
            t.set_fontweight("bold")
        total = sum(x[1] for x in nz)
        ax.text(0, 0, f"共 {total} 台", ha="center", va="center", fontsize=11, fontweight="bold", color="#1E3A5F")
    ax.set_title("设备健康状态分布", fontsize=11.5, fontweight="bold", color="#1E3A5F", pad=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def _build_type_chart(type_counts: dict[str, int]) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(5.2, 3.0), dpi=160)
    if not type_counts:
        ax.text(0.5, 0.5, "暂无数据", ha="center", va="center", fontsize=12)
        ax.axis("off")
    else:
        labels = list(type_counts.keys())
        values = list(type_counts.values())
        palette = ["#2563EB", "#0D9488", "#6366F1", "#64748B"]
        bars = ax.bar(labels, values, color=[palette[i % len(palette)] for i in range(len(labels))], width=0.52)
        for bar, v in zip(bars, values):
            ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.08, f"{v}台", ha="center", va="bottom", fontsize=9.5, color="#1E3A5F", fontweight="bold")
        ax.set_ylim(0, max(values) * 1.3 + 0.5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["left"].set_color("#CBD5E1")
        ax.spines["bottom"].set_color("#CBD5E1")
        ax.grid(axis="y", linestyle="--", alpha=0.4, color="#CBD5E1")
        ax.tick_params(axis="both", labelsize=9.5, colors="#334155")
        ax.set_ylabel("设备数量（台）", fontsize=9, color="#475569")
    ax.set_title("巡检设备类型构成", fontsize=11.5, fontweight="bold", color="#1E3A5F", pad=8)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def generate_word_template(output_path: Path | None = None) -> Path:
    """Create a polished reusable Word (.docx) inspection report template."""
    target = output_path or WORD_TEMPLATE_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()

    for section in doc.sections:
        section.top_margin = Cm(2.0)
        section.bottom_margin = Cm(2.0)
        section.left_margin = Cm(2.0)
        section.right_margin = Cm(2.0)
        hdr = section.header.paragraphs[0]
        hdr.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hdr.add_run("{{org_name}}  |  机房设备巡检报告")
        _set_run_font(hr, size_pt=8.5, color=COLOR_MUTED)
        ftr = section.footer.paragraphs[0]
        ftr.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fr = ftr.add_run("客户：{{customer_name}}  |  巡检日期：{{inspection_date}}  |  内部资料")
        _set_run_font(fr, size_pt=8.5, color=COLOR_MUTED)

    # Cover page
    sp = doc.add_paragraph()
    sp.paragraph_format.space_before = Pt(72)
    tag = doc.add_paragraph()
    tag.alignment = WD_ALIGN_PARAGRAPH.LEFT
    rt = tag.add_run("DATA CENTER INSPECTION REPORT")
    _set_run_font(rt, size_pt=11, bold=True, color=COLOR_ACCENT)

    title_p = doc.add_paragraph()
    title_p.paragraph_format.space_before = Pt(10)
    title_p.paragraph_format.space_after = Pt(14)
    rt2 = title_p.add_run("{{report_title}}")
    _set_run_font(rt2, size_pt=26, bold=True, color=COLOR_PRIMARY)

    sub_p = doc.add_paragraph()
    sub_p.paragraph_format.space_after = Pt(36)
    rs = sub_p.add_run("服务器、存储设备与网络交换机例行健康检查记录")
    _set_run_font(rs, size_pt=12, color=COLOR_MUTED)

    # Cover metadata table (clean human-style fields, no AI/engine metadata)
    meta_tbl = doc.add_table(rows=5, cols=2)
    meta_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(meta_tbl, HEX_BORDER)
    meta_rows = [
        ("客户名称", "{{customer_name}}"),
        ("巡检时间", "{{inspection_date}} {{inspection_time}}"),
        ("总体状态", "{{overall_status}}"),
        ("巡检人员", "{{inspector_name}}"),
        ("出具日期", "{{inspection_date}}"),
    ]
    for i, (k, v) in enumerate(meta_rows):
        c0, c1 = meta_tbl.rows[i].cells
        c0.width = Cm(4.8)
        c1.width = Cm(11.6)
        _set_cell_bg(c0, "F1F5F9")
        _set_cell_padding(c0, 100, 100, 140, 120)
        _set_cell_padding(c1, 100, 100, 140, 120)
        r0 = c0.paragraphs[0].add_run(k)
        _set_run_font(r0, size_pt=10.5, bold=True, color=COLOR_PRIMARY)
        r1 = c1.paragraphs[0].add_run(v)
        _set_run_font(r1, size_pt=10.5, color=COLOR_TEXT)

    note_p = doc.add_paragraph()
    note_p.paragraph_format.space_before = Pt(110)
    note_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    rn = note_p.add_run("内部资料 · 仅限相关运维与管理人员查阅。")
    _set_run_font(rn, size_pt=9, color=COLOR_MUTED)

    doc.add_page_break()

    # Section 1: Executive Summary & Device Inventory List
    def _h1(text: str) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(14)
        p.paragraph_format.space_after = Pt(6)
        r = p.add_run(text)
        _set_run_font(r, size_pt=14.5, bold=True, color=COLOR_PRIMARY)
        pBdr = parse_xml(f'<w:pBdr {nsdecls("w")}><w:bottom w:val="single" w:sz="10" w:space="4" w:color="2563EB"/></w:pBdr>')
        p._p.get_or_add_pPr().append(pBdr)

    def _h2(text: str) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(10)
        p.paragraph_format.space_after = Pt(4)
        r = p.add_run(text)
        _set_run_font(r, size_pt=11.5, bold=True, color=COLOR_PRIMARY)

    _h1("一、巡检概况与设备列表")
    kpi_tbl = doc.add_table(rows=2, cols=5)
    kpi_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(kpi_tbl, HEX_BORDER)
    kpi_headers = [("巡检总数", "1E3A5F"), ("正常", "166534"), ("警告", "92400E"), ("严重", "991B1B"), ("未完成", "475569")]
    kpi_vals = ["{{total_devices}} 台", "{{healthy_count}} 台", "{{warning_count}} 台", "{{critical_count}} 台", "{{unknown_count}} 台"]
    for i, ((lbl, bg), val) in enumerate(zip(kpi_headers, kpi_vals)):
        ch = kpi_tbl.rows[0].cells[i]
        cv = kpi_tbl.rows[1].cells[i]
        _set_cell_bg(ch, bg)
        _set_cell_padding(ch, 70, 70, 60, 60)
        _set_cell_padding(cv, 95, 95, 60, 60)
        ch.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        cv.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(ch.paragraphs[0].add_run(lbl), size_pt=9.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
        _set_run_font(cv.paragraphs[0].add_run(val), size_pt=13, bold=True, color=COLOR_PRIMARY)

    sum_p = doc.add_paragraph()
    sum_p.paragraph_format.space_before = Pt(10)
    sum_p.paragraph_format.space_after = Pt(8)
    sum_p.paragraph_format.line_spacing = 1.45
    _set_run_font(sum_p.add_run("{{executive_summary}}"), size_pt=10.5, color=COLOR_TEXT)

    _h2("1.1 本次巡检设备列表")
    doc.add_paragraph().add_run("{{TABLE_DEVICE_LIST}}")

    _h2("1.2 状态与类型分布")
    doc.add_paragraph().add_run("{{CHARTS_OVERVIEW}}")

    _h1("二、设备检查结论汇总")
    doc.add_paragraph().add_run("{{TABLE_DEVICE_SUMMARY}}")

    _h1("三、异常与告警清单")
    doc.add_paragraph().add_run("{{TABLE_ANOMALIES}}")

    _h1("四、维护与处理建议")
    doc.add_paragraph().add_run("{{SECTION_RECOMMENDATIONS}}")

    _h1("五、单设备检查明细")
    doc.add_paragraph().add_run("{{SECTION_DEVICE_DETAILS}}")

    doc.save(target)
    return target


def _create_device_list_table(doc: Document, devices: list[dict[str, Any]]) -> Any:
    """Chapter 1 device inventory table: name, IP, type, model, serial number, health."""
    headers = ["序号", "设备名称", "管理 IP", "类型", "型号", "序列号", "是否健康"]
    widths = [Cm(1.1), Cm(3.1), Cm(2.5), Cm(1.8), Cm(3.0), Cm(3.4), Cm(1.9)]
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 75, 75, 65, 65)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    for r_idx, d in enumerate(devices):
        row = tbl.add_row()
        vals = [
            str(r_idx + 1),
            d.get("device_name", ""),
            d.get("ip") or d.get("bmc_ip") or "-",
            d.get("device_type_label", ""),
            d.get("model") or "-",
            d.get("serial_number") or "-",
            d.get("health_label", "未知"),
        ]
        for c_idx, v in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = widths[c_idx]
            _set_cell_padding(cell, 65, 65, 65, 65)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if c_idx == 6:
                bg, fg = STATUS_BADGE_COLORS.get(str(d.get("health_status", "unknown")), ("E2E8F0", "475569"))
                _set_cell_bg(cell, bg)
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                rgb = RGBColor(int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16))
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.8, bold=True, color=rgb)
            else:
                if r_idx % 2 == 1:
                    _set_cell_bg(cell, HEX_STRIPE)
                if c_idx in (0, 3):
                    cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.8, color=COLOR_TEXT)
    return tbl._tbl


def _create_device_summary_table(doc: Document, devices: list[dict[str, Any]]) -> Any:
    headers = ["设备名称", "管理 IP", "类型", "厂家", "健康状态", "检查结论"]
    widths = [Cm(3.0), Cm(2.5), Cm(1.8), Cm(2.1), Cm(1.7), Cm(5.7)]
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 80, 80, 80, 80)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    for r_idx, d in enumerate(devices):
        row = tbl.add_row()
        vals = [
            d.get("device_name", ""),
            d.get("ip") or d.get("bmc_ip") or "-",
            d.get("device_type_label", ""),
            d.get("vendor") or "-",
            d.get("health_label", "未知"),
            d.get("summary", ""),
        ]
        for c_idx, v in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = widths[c_idx]
            _set_cell_padding(cell, 65, 65, 75, 75)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if c_idx == 4:
                bg, fg = STATUS_BADGE_COLORS.get(str(d.get("health_status", "unknown")), ("E2E8F0", "475569"))
                _set_cell_bg(cell, bg)
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                rgb = RGBColor(int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16))
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.8, bold=True, color=rgb)
            else:
                if r_idx % 2 == 1:
                    _set_cell_bg(cell, HEX_STRIPE)
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.6, color=COLOR_TEXT)
    return tbl._tbl


def _create_anomalies_table(doc: Document, anomalies: list[dict[str, Any]]) -> Any:
    headers = ["级别", "设备名称", "IP", "异常项", "详细信息"]
    widths = [Cm(1.4), Cm(2.8), Cm(2.5), Cm(3.4), Cm(6.7)]
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_borders(tbl)
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 75, 75, 75, 75)
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    if not anomalies:
        row = tbl.add_row()
        merged = row.cells[0].merge(row.cells[-1])
        merged.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_cell_padding(merged, 90, 90, 80, 80)
        _set_run_font(merged.paragraphs[0].add_run("本次巡检未发现异常或告警项。"), size_pt=9.5, color=RGBColor(0x16, 0x65, 0x34))
        return tbl._tbl

    for r_idx, a in enumerate(anomalies[:60]):
        row = tbl.add_row()
        sev = str(a.get("severity", "warning"))
        vals = [a.get("severity_label", sev), a.get("device_name", ""), a.get("ip", ""), a.get("item", ""), a.get("detail", "")]
        for c_idx, v in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = widths[c_idx]
            _set_cell_padding(cell, 60, 60, 70, 70)
            if c_idx == 0:
                bg, fg = STATUS_BADGE_COLORS.get(sev, ("FEF3C7", "92400E"))
                _set_cell_bg(cell, bg)
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                rgb = RGBColor(int(fg[0:2], 16), int(fg[2:4], 16), int(fg[4:6], 16))
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.5, bold=True, color=rgb)
            else:
                if r_idx % 2 == 1:
                    _set_cell_bg(cell, HEX_STRIPE)
                _set_run_font(cell.paragraphs[0].add_run(str(v)), size_pt=8.3, color=COLOR_TEXT)
    return tbl._tbl


def _replace_marker_with_charts(doc: Document, anchor_p: Any, stats: dict[str, int], type_counts: dict[str, int]) -> None:
    anchor_p.clear()
    tbl = doc.add_table(rows=1, cols=2)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    c0, c1 = tbl.rows[0].cells
    c0.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    c1.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    c0.paragraphs[0].add_run().add_picture(_build_health_chart(stats), width=Cm(8.1))
    c1.paragraphs[0].add_run().add_picture(_build_type_chart(type_counts), width=Cm(8.1))
    _insert_element_after(anchor_p._p, tbl._tbl)


def _replace_marker_with_recommendations(anchor_p: Any, recommendations: list[str]) -> None:
    anchor_p.clear()
    prev = anchor_p
    for idx, rec in enumerate(recommendations, start=1):
        p = _insert_paragraph_after(prev)
        p.paragraph_format.space_after = Pt(4)
        p.paragraph_format.line_spacing = 1.35
        _set_run_font(p.add_run(f"{idx}. "), size_pt=10, bold=True, color=COLOR_ACCENT)
        _set_run_font(p.add_run(rec), size_pt=10, color=COLOR_TEXT)
        prev = p


def _replace_marker_with_device_details(anchor_p: Any, devices: list[dict[str, Any]]) -> None:
    anchor_p.clear()
    prev = anchor_p
    for d in devices:
        title_p = _insert_paragraph_after(prev)
        title_p.paragraph_format.space_before = Pt(8)
        title_p.paragraph_format.space_after = Pt(3)
        _set_run_font(
            title_p.add_run(f"■ {d.get('device_name', '')}（{d.get('ip', '')}）  —  [{d.get('health_label', '未知')}]"),
            size_pt=10.5,
            bold=True,
            color=COLOR_PRIMARY,
        )
        prev = title_p

        meta_p = _insert_paragraph_after(prev)
        meta_p.paragraph_format.space_after = Pt(2)
        meta_text = (
            f"类型：{d.get('device_type_label', '')}  |  厂家/型号：{d.get('vendor', '')} {d.get('model', '')}  |  "
            f"序列号：{d.get('serial_number') or '-'}  |  位置：{d.get('location') or '-'}"
        )
        _set_run_font(meta_p.add_run(meta_text), size_pt=9, color=COLOR_MUTED)
        prev = meta_p

        sum_p = _insert_paragraph_after(prev)
        sum_p.paragraph_format.space_after = Pt(2)
        _set_run_font(sum_p.add_run("检查情况："), size_pt=9.5, bold=True, color=COLOR_TEXT)
        _set_run_font(sum_p.add_run(str(d.get("summary", ""))), size_pt=9.5, color=COLOR_TEXT)
        prev = sum_p

        findings = d.get("findings") or []
        if findings:
            for f in findings[:8]:
                fp = _insert_paragraph_after(prev)
                fp.paragraph_format.left_indent = Cm(0.5)
                fp.paragraph_format.space_after = Pt(1.5)
                sev_lbl = "严重" if f["severity"] == "critical" else ("警告" if f["severity"] == "warning" else "提示")
                sev_col = RGBColor(0x99, 0x1B, 0x1B) if f["severity"] == "critical" else RGBColor(0x92, 0x40, 0x0E)
                _set_run_font(fp.add_run(f"• [{sev_lbl}] {f['item']}："), size_pt=9, bold=True, color=sev_col)
                _set_run_font(fp.add_run(str(f["detail"])), size_pt=9, color=COLOR_TEXT)
                prev = fp

        recs = d.get("recommendations") or []
        if recs:
            rp = _insert_paragraph_after(prev)
            rp.paragraph_format.space_after = Pt(4)
            _set_run_font(rp.add_run("处置建议："), size_pt=9.2, bold=True, color=COLOR_ACCENT)
            cleaned_recs = [str(r).strip().rstrip("。；;") for r in recs if str(r).strip()]
            _set_run_font(rp.add_run("；".join(cleaned_recs) + ("。" if cleaned_recs else "")), size_pt=9.2, color=COLOR_TEXT)
            prev = rp


def generate_word_report(analysis: dict[str, Any], output_path: Path, template_path: Path | None = None) -> Path:
    """Fill Word report template with analysis data and save to output_path."""
    tpl = template_path or WORD_TEMPLATE_FILE
    if not tpl.exists():
        generate_word_template(tpl)

    doc = Document(str(tpl))
    stats = analysis.get("stats", {})
    mapping = {
        "org_name": str(analysis.get("org_name", "IT 基础设施运维中心")),
        "report_title": str(analysis.get("title", "机房设备巡检报告")),
        "customer_name": str(analysis.get("customer_name", "")),
        "inspection_date": str(analysis.get("inspection_date", "")),
        "inspection_time": str(analysis.get("inspection_time", "")),
        "overall_status": str(analysis.get("overall_status", "")),
        "inspector_name": str(analysis.get("inspector_name", "运维工程师")),
        "generated_at": str(analysis.get("generated_at", "")),
        "total_devices": str(stats.get("total", 0)),
        "healthy_count": str(stats.get("healthy", 0)),
        "warning_count": str(stats.get("warning", 0)),
        "critical_count": str(stats.get("critical", 0)),
        "unknown_count": str(stats.get("unknown", 0)),
        "executive_summary": str(analysis.get("executive_summary", "")),
    }

    # Replace placeholders in headers, footers, tables, and body paragraphs
    for section in doc.sections:
        for p in section.header.paragraphs:
            _replace_in_paragraph(p, mapping)
        for p in section.footer.paragraphs:
            _replace_in_paragraph(p, mapping)

    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _replace_in_paragraph(p, mapping)

    markers_found: set[str] = set()
    for p in list(doc.paragraphs):
        txt = "".join(r.text for r in p.runs).strip()
        if txt == "{{TABLE_DEVICE_LIST}}":
            p.clear()
            _insert_element_after(p._p, _create_device_list_table(doc, analysis.get("devices", [])))
            markers_found.add("TABLE_DEVICE_LIST")
        elif txt == "{{CHARTS_OVERVIEW}}":
            _replace_marker_with_charts(doc, p, stats, analysis.get("type_counts", {}))
            markers_found.add("CHARTS_OVERVIEW")
        elif txt == "{{TABLE_DEVICE_SUMMARY}}":
            p.clear()
            _insert_element_after(p._p, _create_device_summary_table(doc, analysis.get("devices", [])))
            markers_found.add("TABLE_DEVICE_SUMMARY")
        elif txt == "{{TABLE_ANOMALIES}}":
            p.clear()
            _insert_element_after(p._p, _create_anomalies_table(doc, analysis.get("anomalies", [])))
            markers_found.add("TABLE_ANOMALIES")
        elif txt == "{{SECTION_RECOMMENDATIONS}}":
            _replace_marker_with_recommendations(p, analysis.get("overall_recommendations", []))
            markers_found.add("SECTION_RECOMMENDATIONS")
        elif txt == "{{SECTION_DEVICE_DETAILS}}":
            _replace_marker_with_device_details(p, analysis.get("devices", []))
            markers_found.add("SECTION_DEVICE_DETAILS")
        else:
            _replace_in_paragraph(p, mapping)

    # Graceful fallback if user uploaded a custom .docx without section markers
    if "TABLE_DEVICE_LIST" not in markers_found:
        h = doc.add_paragraph()
        _set_run_font(h.add_run("巡检设备列表"), size_pt=13, bold=True, color=COLOR_PRIMARY)
        _create_device_list_table(doc, analysis.get("devices", []))
    if "TABLE_DEVICE_SUMMARY" not in markers_found:
        h = doc.add_paragraph()
        _set_run_font(h.add_run("设备检查结论汇总"), size_pt=13, bold=True, color=COLOR_PRIMARY)
        _create_device_summary_table(doc, analysis.get("devices", []))
    if "TABLE_ANOMALIES" not in markers_found:
        h = doc.add_paragraph()
        _set_run_font(h.add_run("异常与告警清单"), size_pt=13, bold=True, color=COLOR_PRIMARY)
        _create_anomalies_table(doc, analysis.get("anomalies", []))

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


def _create_manual_device_list_table(doc: Document, devices: list[dict[str, Any]]) -> Any:
    """Chapter 1.1 device inventory table grouped by category, every device marked 健康."""
    headers = ["序号", "设备名称", "BMC / 管理 IP", "类型", "型号", "序列号", "是否健康"]
    widths = [Cm(1.1), Cm(3.1), Cm(2.5), Cm(1.8), Cm(3.0), Cm(3.4), Cm(1.9)]
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 75, 75, 65, 65)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    if not devices:
        row = tbl.add_row()
        merged = row.cells[0].merge(row.cells[-1])
        merged.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_cell_padding(merged, 90, 90, 80, 80)
        _set_run_font(merged.paragraphs[0].add_run("当前客户暂未录入设备，可在此手工补充。"), size_pt=9, color=COLOR_MUTED)
        return tbl._tbl

    grouped: dict[str, list[dict[str, Any]]] = {}
    for d in devices:
        dt = str(d.get("device_type") or "other")
        if dt not in _TYPE_CN:
            dt = "other"
        grouped.setdefault(dt, []).append(d)

    seq = 0
    bg_ok, fg_ok = STATUS_BADGE_COLORS["healthy"]
    rgb_ok = RGBColor(int(fg_ok[0:2], 16), int(fg_ok[2:4], 16), int(fg_ok[4:6], 16))

    for dt in _TYPE_ORDER:
        items = grouped.get(dt)
        if not items:
            continue
        items_sorted = sorted(items, key=lambda x: str(x.get("name") or ""))
        cat_row = tbl.add_row()
        merged = cat_row.cells[0].merge(cat_row.cells[-1])
        _set_cell_bg(merged, "E2E8F0")
        _set_cell_padding(merged, 60, 60, 80, 80)
        _set_run_font(merged.paragraphs[0].add_run(f"{_TYPE_CN[dt]}（共 {len(items_sorted)} 台）"), size_pt=9, bold=True, color=COLOR_PRIMARY)

        for local_idx, d in enumerate(items_sorted):
            seq += 1
            row = tbl.add_row()
            addr = str(d.get("bmc_ip") or d.get("ip") or "").strip() or "-"
            vals = [
                str(seq),
                str(d.get("name") or "-"),
                addr,
                _TYPE_CN[dt],
                str(d.get("model") or "-"),
                str(d.get("serial_number") or "-"),
                "健康",
            ]
            for c_idx, v in enumerate(vals):
                cell = row.cells[c_idx]
                cell.width = widths[c_idx]
                _set_cell_padding(cell, 65, 65, 65, 65)
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                if c_idx == 6:
                    _set_cell_bg(cell, bg_ok)
                    cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    _set_run_font(cell.paragraphs[0].add_run(v), size_pt=8.8, bold=True, color=rgb_ok)
                else:
                    if local_idx % 2 == 1:
                        _set_cell_bg(cell, HEX_STRIPE)
                    if c_idx in (0, 3):
                        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                    _set_run_font(cell.paragraphs[0].add_run(v), size_pt=8.8, color=COLOR_TEXT)
    return tbl._tbl


def _set_row_height(row: Any, height_cm: float = 0.72) -> None:
    trPr = row._tr.get_or_add_trPr()
    trHeight = OxmlElement("w:trHeight")
    trHeight.set(qn("w:val"), str(int(height_cm * 567)))
    trHeight.set(qn("w:hRule"), "atLeast")
    trPr.append(trHeight)


def _create_blank_table(doc: Document, headers: list[str], widths: list[Any], blank_rows: int = 3) -> Any:
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 75, 75, 75, 75)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=9, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))
    for _ in range(blank_rows):
        row = tbl.add_row()
        _set_row_height(row, 0.75)
        for c_idx in range(len(headers)):
            cell = row.cells[c_idx]
            cell.width = widths[c_idx]
            _set_cell_padding(cell, 65, 65, 70, 70)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_run_font(cell.paragraphs[0].add_run(""), size_pt=8.8, color=COLOR_TEXT)
    return tbl._tbl


def _build_manual_checklist_table(
    doc: Document,
    checklist: list[tuple[str, str]],
    headers: list[str],
    widths: list[Any],
    rgb_ok: RGBColor,
    bg_ok: str,
) -> Any:
    tbl = doc.add_table(rows=1, cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)
    hdr_trPr = tbl.rows[0]._tr.get_or_add_trPr()
    hdr_trPr.append(OxmlElement("w:tblHeader"))
    hdr_trPr.append(OxmlElement("w:cantSplit"))
    for i, h in enumerate(headers):
        cell = tbl.rows[0].cells[i]
        cell.width = widths[i]
        _set_cell_bg(cell, HEX_PRIMARY)
        _set_cell_padding(cell, 48, 48, 60, 60)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_run_font(cell.paragraphs[0].add_run(h), size_pt=8.5, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    for r_idx, (item_name, item_desc) in enumerate(checklist):
        row = tbl.add_row()
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        vals = [str(r_idx + 1), item_name, item_desc, "正常", ""]
        for c_idx, v in enumerate(vals):
            cell = row.cells[c_idx]
            cell.width = widths[c_idx]
            _set_cell_padding(cell, 40, 40, 60, 60)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if c_idx == 3:
                _set_cell_bg(cell, bg_ok)
                cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                _set_run_font(cell.paragraphs[0].add_run(v), size_pt=8.4, bold=True, color=rgb_ok)
            else:
                if r_idx % 2 == 1:
                    _set_cell_bg(cell, HEX_STRIPE)
                if c_idx == 0:
                    cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
                _set_run_font(cell.paragraphs[0].add_run(v), size_pt=8.4, bold=(c_idx == 1), color=COLOR_TEXT)
    return tbl._tbl


def _replace_marker_with_manual_details(doc: Document, anchor_p: Any, devices: list[dict[str, Any]]) -> None:
    """Chapter 5 grouped by device type, with an independent subsection + checklist table per device."""
    anchor_p.clear()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for d in devices:
        dt = str(d.get("device_type") or "other")
        if dt not in _TYPE_CN:
            dt = "other"
        grouped.setdefault(dt, []).append(d)

    active_types = [dt for dt in _TYPE_ORDER if grouped.get(dt)]
    if not active_types:
        active_types = ["server", "storage", "switch"]

    bg_ok, fg_ok = STATUS_BADGE_COLORS["healthy"]
    rgb_ok = RGBColor(int(fg_ok[0:2], 16), int(fg_ok[2:4], 16), int(fg_ok[4:6], 16))
    headers = ["序号", "巡检项", "检查内容", "巡检结果", "备注"]
    widths = [Cm(1.0), Cm(3.4), Cm(6.9), Cm(1.8), Cm(3.7)]

    prev: Any = anchor_p._p
    for sec_idx, dt in enumerate(active_types, start=1):
        dev_list = sorted(grouped.get(dt, []), key=lambda x: str(x.get("name") or ""))
        checklist = _MANUAL_CHECKLIST_BY_TYPE.get(dt, _MANUAL_CHECKLIST_BY_TYPE["other"])

        group_h = doc.add_paragraph()
        group_h.paragraph_format.space_before = Pt(12)
        group_h.paragraph_format.space_after = Pt(4)
        group_h.paragraph_format.keep_with_next = True
        cnt_txt = f"（共 {len(dev_list)} 台）" if dev_list else ""
        _set_run_font(group_h.add_run(f"5.{sec_idx} {_TYPE_CN[dt]}{cnt_txt}"), size_pt=12, bold=True, color=COLOR_PRIMARY)
        _insert_element_after(prev, group_h._p)
        prev = group_h._p

        if not dev_list:
            tbl_el = _build_manual_checklist_table(doc, checklist, headers, widths, rgb_ok, bg_ok)
            _insert_element_after(prev, tbl_el)
            prev = tbl_el
            continue

        for dev_idx, d in enumerate(dev_list, start=1):
            d_name = str(d.get("name") or f"{_TYPE_CN[dt]}-{dev_idx}")
            d_addr = str(d.get("bmc_ip") or d.get("ip") or "").strip() or "待填写"
            d_vendor = str(d.get("vendor") or "-")
            d_model = str(d.get("model") or "-")
            d_sn = str(d.get("serial_number") or "-")
            d_loc = str(d.get("location") or "-")

            dev_h = doc.add_paragraph()
            dev_h.paragraph_format.space_before = Pt(8)
            dev_h.paragraph_format.space_after = Pt(1.5)
            dev_h.paragraph_format.keep_with_next = True
            _set_run_font(
                dev_h.add_run(f"5.{sec_idx}.{dev_idx} {d_name}（{d_addr}）"),
                size_pt=10.2,
                bold=True,
                color=COLOR_PRIMARY,
            )
            _insert_element_after(prev, dev_h._p)
            prev = dev_h._p

            meta_p = doc.add_paragraph()
            meta_p.paragraph_format.space_after = Pt(3)
            meta_p.paragraph_format.keep_with_next = True
            _set_run_font(
                meta_p.add_run(f"厂家：{d_vendor}  |  型号：{d_model}  |  序列号：{d_sn}  |  位置：{d_loc}"),
                size_pt=8.4,
                color=COLOR_MUTED,
            )
            _insert_element_after(prev, meta_p._p)
            prev = meta_p._p

            tbl_el = _build_manual_checklist_table(doc, checklist, headers, widths, rgb_ok, bg_ok)
            _insert_element_after(prev, tbl_el)
            prev = tbl_el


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
    """Build a ready-to-edit manual inspection Word (.docx) matching the auto report style."""
    from datetime import datetime

    now = datetime.now()
    date_str = inspection_date.strip() or now.strftime("%Y-%m-%d")
    time_str = now.strftime("%H:%M")
    gen_at = now.strftime("%Y-%m-%d %H:%M:%S")
    title = report_title.strip() or f"{customer_name} 机房设备巡检报告"

    type_counts: dict[str, int] = {}
    for d in devices:
        dt = str(d.get("device_type") or "other")
        lbl = _TYPE_CN.get(dt, "其他设备")
        type_counts[lbl] = type_counts.get(lbl, 0) + 1

    total = len(devices)
    stats = {"total": total, "healthy": total, "warning": 0, "critical": 0, "unknown": 0}
    breakdown = "、".join(f"{k} {v} 台" for k, v in type_counts.items())
    if total:
        exec_sum = f"本次共对「{customer_name}」机房的 {total} 台设备（{breakdown}）进行了例行巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"
    else:
        exec_sum = f"本次对「{customer_name}」机房设备进行了例行巡检，全部设备运行状态正常，未发现硬件故障或异常告警。"

    tpl = template_path or WORD_TEMPLATE_FILE
    if not tpl.exists():
        generate_word_template(tpl)

    doc = Document(str(tpl))
    mapping = {
        "org_name": org_name,
        "report_title": title,
        "customer_name": customer_name,
        "inspection_date": date_str,
        "inspection_time": time_str,
        "overall_status": "运行正常",
        "inspector_name": inspector_name,
        "generated_at": gen_at,
        "total_devices": str(total),
        "healthy_count": str(total),
        "warning_count": "0",
        "critical_count": "0",
        "unknown_count": "0",
        "executive_summary": exec_sum,
    }

    for section in doc.sections:
        for p in section.header.paragraphs:
            _replace_in_paragraph(p, mapping)
        for p in section.footer.paragraphs:
            _replace_in_paragraph(p, mapping)

    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for p in cell.paragraphs:
                    _replace_in_paragraph(p, mapping)

    for p in list(doc.paragraphs):
        txt = "".join(r.text for r in p.runs).strip()
        if txt == "{{TABLE_DEVICE_LIST}}":
            p.clear()
            _insert_element_after(p._p, _create_manual_device_list_table(doc, devices))
        elif txt == "{{CHARTS_OVERVIEW}}":
            _replace_marker_with_charts(doc, p, stats, type_counts or {"暂无设备": 0})
        elif txt == "{{TABLE_DEVICE_SUMMARY}}":
            p.clear()
            _insert_element_after(
                p._p,
                _create_blank_table(
                    doc,
                    ["设备名称", "管理 IP", "类型", "厂家", "健康状态", "检查结论"],
                    [Cm(3.0), Cm(2.5), Cm(1.8), Cm(2.1), Cm(1.7), Cm(5.7)],
                    blank_rows=3,
                ),
            )
        elif txt == "{{TABLE_ANOMALIES}}":
            p.clear()
            _insert_element_after(
                p._p,
                _create_blank_table(
                    doc,
                    ["级别", "设备名称", "IP", "异常项", "详细信息"],
                    [Cm(1.4), Cm(2.8), Cm(2.5), Cm(3.4), Cm(6.7)],
                    blank_rows=3,
                ),
            )
        elif txt == "{{SECTION_RECOMMENDATIONS}}":
            _replace_marker_with_recommendations(p, ["各设备运行状态正常，建议保持常规巡检周期并持续关注硬件健康与固件版本。"])
        elif txt == "{{SECTION_DEVICE_DETAILS}}":
            _replace_marker_with_manual_details(doc, p, devices)
        else:
            _replace_in_paragraph(p, mapping)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
