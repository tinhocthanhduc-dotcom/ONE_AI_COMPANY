"use client";
import { useEffect, useState } from "react";
import { text } from "./report.mjs";
import { int, vnd } from "./revenue.mjs";
import { FLAGS, FLAG_CLASS, qty } from "./stock.mjs";

// ONE-180: the stock list edited in place. "Sửa" turns one row into fields; "Lưu" posts that row to
// /actions/stock-item (a plain form POST: the API writes a count for a new stock or cost, and keeps name and price
// as the SKU's settings). One row is edited at a time; Esc cancels. "+ Thêm sản phẩm" adds a row for a new SKU.
const FORM = "stock-edit";

function plain(v) {
  return v === null || v === undefined ? "" : String(v);
}

function Field({ name, value, label, wide, numeric, autoFocus, hint }) {
  return (
    <input form={FORM} name={name} defaultValue={value} aria-label={label} placeholder={hint} autoFocus={autoFocus}
      inputMode={numeric ? "decimal" : undefined} className={wide ? "cell-input wide" : "cell-input"}
      maxLength={numeric ? 20 : 300} autoComplete="off" />
  );
}

function EditRow({ item, isNew, onCancel }) {
  return (
    <tr className="row-edit">
      <td>{isNew ? <Field name="sku" label="SKU" value="" hint="SKU" autoFocus /> : <>{text(item.sku)}<input type="hidden" form={FORM} name="sku" value={item.sku} /></>}</td>
      <td><Field name="name" label="Tên" value={plain(item?.name)} hint="Tên hàng" wide autoFocus={!isNew} /></td>
      <td><Field name="on_hand" label="Tồn" value={plain(item?.on_hand)} hint="Số tồn" numeric /></td>
      <td><Field name="unit_cost" label="Giá vốn (đ)" value={plain(item?.unit_cost_minor)} hint="Giá vốn" numeric /></td>
      <td><Field name="sale_price" label="Giá bán (đ)" value={plain(item?.sale_price_minor)} hint="Giá bán" numeric /></td>
      <td colSpan={3}>
        {isNew ? <input type="hidden" form={FORM} name="new" value="1" /> : (
          <>
            <input type="hidden" form={FORM} name="orig_name" value={plain(item.name)} />
            <input type="hidden" form={FORM} name="orig_on_hand" value={plain(item.on_hand)} />
            <input type="hidden" form={FORM} name="orig_unit_cost" value={plain(item.unit_cost_minor)} />
            <input type="hidden" form={FORM} name="orig_sale_price" value={plain(item.sale_price_minor)} />
          </>
        )}
        <small className="cell-hint">Sửa số tồn = kiểm kho hôm nay. Sửa giá vốn = giá vốn từ nay.</small>
      </td>
      <td className="cell-actions">
        <button type="submit" form={FORM}>Lưu</button>
        <button type="button" className="btn-quiet" onClick={onCancel}>Hủy</button>
      </td>
    </tr>
  );
}

export default function StockTable({ items, windowDays, filter }) {
  const [editing, setEditing] = useState(null); // sku, "+new" or null
  useEffect(() => {
    if (!editing) return undefined;
    const esc = (e) => { if (e.key === "Escape") setEditing(null); };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [editing]);
  return (
    <>
      <form id={FORM} method="post" action="/actions/stock-item" hidden>
        <input type="hidden" name="loc" value={filter} />
      </form>
      <div className="table-tools">
        <button type="button" className="btn-quiet" onClick={() => setEditing("+new")} disabled={editing === "+new"}>+ Thêm sản phẩm</button>
        <small>Bấm <b>Sửa</b> ở dòng cần sửa: tên, số tồn, giá vốn, giá bán. Enter để lưu, Esc để hủy.</small>
      </div>
      <table className="stock-table" data-cards>
        <thead><tr><th scope="col">SKU</th><th scope="col">Tên</th><th scope="col">Tồn</th><th scope="col">Giá vốn</th><th scope="col">Giá bán</th><th scope="col">Lãi / SP</th><th scope="col">Bán {int(windowDays)} ngày</th><th scope="col">Tình trạng</th><th scope="col"><span className="sr-only">Thao tác</span></th></tr></thead>
        <tbody>
          {editing === "+new" ? <EditRow isNew onCancel={() => setEditing(null)} /> : null}
          {items.length === 0 && editing !== "+new" ? (
            <tr><td colSpan={9} className="empty">Chưa có hàng nào. Bấm “+ Thêm sản phẩm” hoặc dán danh sách từ Excel ở dưới.</td></tr>
          ) : null}
          {items.map((i) => editing === i.sku ? <EditRow key={i.sku} item={i} onCancel={() => setEditing(null)} /> : (
            <tr key={i.sku}>
              <td>{text(i.sku)}</td>
              <td>{text(i.name) || "—"}</td>
              <td>{qty(i.on_hand)}</td>
              <td>{i.unit_cost_minor === null || i.unit_cost_minor === undefined ? "—" : vnd(i.unit_cost_minor)}</td>
              <td>{i.sale_price_minor === null || i.sale_price_minor === undefined ? "—" : vnd(i.sale_price_minor)}</td>
              <td>{i.margin_minor === null || i.margin_minor === undefined ? "—" : <span className={i.below_cost ? "neg" : undefined}>{vnd(i.margin_minor)}</span>}</td>
              <td>{qty(i.sold_30d)}</td>
              <td>
                <span className={`badge ${FLAG_CLASS[i.flag] || ""}`}>{FLAGS[i.flag] || "—"}</span>
                {i.below_cost ? <span className="badge state-bad">Dưới giá vốn</span> : null}
                {i.days_left !== null && i.days_left !== undefined && i.flag !== "out" ? <small>Đủ bán {int(i.days_left)} ngày</small> : null}
                {i.counted ? null : <small>Chưa kiểm kho</small>}
              </td>
              <td className="cell-actions"><button type="button" className="btn-quiet" onClick={() => setEditing(i.sku)} aria-label={`Sửa ${text(i.sku)}`}>Sửa</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
