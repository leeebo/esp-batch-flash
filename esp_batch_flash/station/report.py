"""Generate a fresh workbook, with untrusted cells explicitly stored as text."""

from uuid import uuid4


def export(store, lot):
    try:
        from openpyxl import Workbook
    except ImportError as exc:
        raise ValueError("INSTALL_REPORT_EXTRA") from exc
    rows = store.history(lot)
    book = Workbook()
    book.remove(book.active)
    summary = dict(store.one("SELECT * FROM lots WHERE lot=?", lot), **store.stats(lot))
    for title, data in [
        ("批次", [summary]),
        ("生产流水", rows["runs"]),
        ("异常", [r for r in rows["runs"] if r["state"]]),
        ("事件", rows["events"]),
    ]:
        sheet = book.create_sheet(title)
        sheet.freeze_panes = "A2"
        if data:
            sheet.append(list(data[0]))
        for number, row in enumerate(data, 2):
            for col, value in enumerate(row.values(), 1):
                cell = sheet.cell(number, col, value)
                if isinstance(value, str):
                    cell.data_type = "s"
        sheet.auto_filter.ref = sheet.dimensions
        for col in sheet.columns:
            sheet.column_dimensions[col[0].column_letter].width = min(
                52, max(14, max(len(str(c.value)) for c in col) + 3)
            )
    path = store.root / f"report-{uuid4().hex}.xlsx"
    book.save(path)
    return str(path)


def csv_export(store, lot, query):
    import csv

    path = store.root / f"runs-{uuid4().hex}.csv"
    rows = store.history(lot, query)["runs"]
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        if rows:
            writer.writerow(rows[0])
        for row in rows:
            writer.writerow(
                "'" + v
                if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                else v
                for v in row.values()
            )
    return str(path)
