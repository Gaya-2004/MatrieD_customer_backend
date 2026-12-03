import os
import re
from datetime import datetime
from typing import Any, Optional
import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import SessionLocal
from ..models.restaurant import Restaurant
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class WhatsAppBillBundleRequest(BaseModel):
    phone: str
    bill_number: Optional[Any] = None
    restaurant_id: Optional[int] = None
    bill: Optional[dict[str, Any]] = None


def normalize_whatsapp_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", str(phone or ""))
    if len(digits) == 10:
        return f"91{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        return f"91{digits[1:]}"
    if len(digits) > 10:
        return digits
    return ""


def _sanitize_pdf_text(text: Any) -> str:
    cleaned = re.sub(r"[^\x20-\x7E]", " ", str(text or ""))
    return cleaned.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def generate_invoice_pdf_bytes(bill: dict[str, Any], restaurant: Optional[Restaurant] = None) -> bytes:
    hotel = bill.get("hotel") or {}
    hotel_name = (restaurant.name if restaurant and restaurant.name else None) or hotel.get("name") or "MaitreD Restaurant"
    address = (restaurant.address if restaurant and restaurant.address else None) or hotel.get("address") or ""
    phone = (restaurant.phone if restaurant and restaurant.phone else None) or hotel.get("phone") or ""
    gstin = (restaurant.gst_number if restaurant and restaurant.gst_number else None) or hotel.get("gstin") or ""

    sep = "-" * 48
    lines = [hotel_name.upper()]
    if address:
        lines.append(address)
    if phone:
        lines.append(f"Tel: {phone}")
    if gstin:
        lines.append(f"GSTIN: {gstin}")
    lines.append(sep)
    bill_no = bill.get("billNo") or bill.get("bill_number") or "-"
    lines.append(f"TAX INVOICE / BILL NO: {bill_no}")
    lines.append(f"Date: {bill.get('dateStr') or datetime.now().strftime('%d/%m/%Y %I:%M %p')}")
    lines.append(f"Mode: {bill.get('orderModeLabel') or bill.get('orderType') or 'Takeaway'}")
    lines.append(f"Payment: {bill.get('paymentMethod') or 'Cash'}")
    if bill.get("customerName"):
        lines.append(f"Customer: {bill['customerName']}")
    if bill.get("customerPhone"):
        lines.append(f"Phone: {bill['customerPhone']}")
    lines.append(sep)
    lines.append(f"{'ITEM':<22} {'QTY':>5} {'RATE':>8} {'AMT':>10}")
    lines.append(sep)

    items = bill.get("items") if isinstance(bill.get("items"), list) else []
    computed_sub = 0.0
    for item in items:
        qty = float(item.get("quantity") or item.get("qty") or 1)
        rate = float(item.get("price") or item.get("rate") or 0)
        amt = qty * rate
        computed_sub += amt
        name = str(item.get("name") or item.get("description") or item.get("item_name") or "Item")
        qty_str = f"{qty:.0f}" if qty == int(qty) else f"{qty:.2f}"
        if len(name) > 22:
            lines.append(name[:48])
            lines.append(f"{'':<22} {qty_str:>5} {rate:>8.2f} {amt:>10.2f}")
        else:
            lines.append(f"{name:<22} {qty_str:>5} {rate:>8.2f} {amt:>10.2f}")

    lines.append(sep)
    subtotal = float(bill.get("subtotal") if bill.get("subtotal") is not None else computed_sub)
    extra_charges = float(bill.get("extraCharges") or 0.0)
    total = float(bill.get("total") if bill.get("total") is not None else (subtotal + extra_charges))

    lines.append(f"{'Subtotal:':<37} {('Rs.' + f'{subtotal:.2f}'):>10}")
    if extra_charges > 0:
        lines.append(f"{'Extra Charges:':<37} {('Rs.' + f'{extra_charges:.2f}'):>10}")
    lines.append(f"{'GRAND TOTAL:':<37} {('Rs.' + f'{total:.2f}'):>10}")
    lines.append(sep)
    lines.append("Thank you for your order! Visit again.")

    page_width = 595
    page_height = max(420, 120 + len(lines) * 14)
    y = page_height - 40
    text_ops = ["BT", "/F1 10 Tf"]
    for line in lines:
        text_ops.append(f"1 0 0 1 36 {y} Tm ({_sanitize_pdf_text(line)}) Tj")
        y -= 14
    text_ops.append("ET")
    stream_content = "\n".join(text_ops).encode("latin-1", "replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        f"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {page_width} {page_height}] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n".encode("ascii"),
        b"4 0 obj\n<< /Length " + str(len(stream_content)).encode("ascii") + b" >>\nstream\n" + stream_content + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(pdf))
        pdf.extend(obj)
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        pdf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    pdf.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii"))
    return bytes(pdf)


def format_companion_text_receipt(bill: dict[str, Any], restaurant: Optional[Restaurant] = None) -> str:
    hotel = bill.get("hotel") or {}
    hotel_name = (restaurant.name if restaurant and restaurant.name else None) or hotel.get("name") or "MaitreD Restaurant"
    bill_no = bill.get("billNo") or bill.get("bill_number") or "-"
    lines = [
        f"*{hotel_name}*",
        f"Bill No: *{bill_no}*",
        f"Date: {bill.get('dateStr') or datetime.now().strftime('%d/%m/%Y %I:%M %p')}",
        f"Mode: {bill.get('orderModeLabel') or bill.get('orderType') or 'Takeaway'}",
        "--------------------------------",
    ]
    items = bill.get("items") if isinstance(bill.get("items"), list) else []
    computed_total = 0.0
    for item in items:
        qty = float(item.get("quantity") or item.get("qty") or 1)
        rate = float(item.get("price") or item.get("rate") or 0)
        amt = qty * rate
        computed_total += amt
        qty_str = f"{qty:.0f}" if qty == int(qty) else f"{qty:.2f}"
        name = item.get("name") or item.get("description") or item.get("item_name") or "Item"
        lines.append(f"{name} x {qty_str} = Rs.{amt:.2f}")
    lines.append("--------------------------------")
    total = float(bill.get("total") if bill.get("total") is not None else computed_total)
    lines.append(f"*Total: Rs.{total:.2f}*")
    lines.append("Thank you for your order!")
    return "\n".join(lines)


def _get_whatsapp_setting(key: str, default: str = "") -> str:
    val = (os.getenv(key) or "").strip()
    if val:
        return val
    env_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".env"))
    if os.path.exists(env_path):
        vals = dotenv_values(env_path)
        return str(vals.get(key) or default).strip()
    return default


@router.post("/api/v1/whatsapp/send-bill-bundle")
def send_whatsapp_bill_bundle(
    payload: WhatsAppBillBundleRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Send PDF invoice template + itemized WhatsApp receipt via Meta Cloud API."""
    require_role(user, ["SUPER_ADMIN", "HOTEL_ADMIN", "MANAGER", "ADMIN", "CASHIER"])
    effective_rid = resolve_restaurant_id(user, payload.restaurant_id)

    token = _get_whatsapp_setting("WHATSAPP_API_TOKEN")
    phone_number_id = _get_whatsapp_setting("WHATSAPP_PHONE_NUMBER_ID")
    template_name = _get_whatsapp_setting("WHATSAPP_TEMPLATE_NAME", "data_udipi_reciept") or "data_udipi_reciept"

    if not token or not phone_number_id:
        raise HTTPException(status_code=503, detail="Meta WhatsApp API credentials are not configured on server")

    to_phone = normalize_whatsapp_phone(payload.phone)
    if not to_phone:
        raise HTTPException(status_code=400, detail="Valid 10-digit customer phone number is required")

    restaurant = (
        db.query(Restaurant).filter(Restaurant.id == effective_rid).first()
        if effective_rid is not None
        else None
    )

    bill = dict(payload.bill or {})
    if payload.bill_number is not None and "billNo" not in bill:
        bill["billNo"] = payload.bill_number
    bill.setdefault("customerPhone", payload.phone)

    bill_no_str = str(bill.get("billNo") or bill.get("bill_number") or "BILL")
    date_param = str(bill.get("dateShort") or datetime.now().strftime("%d/%m/%Y"))
    total_val = float(bill.get("total") or 0.0)
    total_param = f"Rs.{total_val:.2f}"
    filename = f"Invoice_{re.sub(r'[^a-zA-Z0-9_-]', '', bill_no_str) or 'BILL'}.pdf"

    pdf_bytes = generate_invoice_pdf_bytes(bill, restaurant)
    auth_headers = {"Authorization": f"Bearer {token}"}

    try:
        with httpx.Client(timeout=20.0) as client:
            media_res = client.post(
                f"https://graph.facebook.com/v21.0/{phone_number_id}/media",
                headers=auth_headers,
                data={"messaging_product": "whatsapp", "type": "application/pdf"},
                files={"file": (filename, pdf_bytes, "application/pdf")},
            )
            media_json = media_res.json() if media_res.content else {}
            if media_res.status_code >= 400 or not media_json.get("id"):
                err_msg = (media_json.get("error") or {}).get("message") or f"Media upload failed ({media_res.status_code})"
                raise HTTPException(status_code=502, detail=err_msg)

            media_id = media_json["id"]

            template_payload = {
                "messaging_product": "whatsapp",
                "to": to_phone,
                "type": "template",
                "template": {
                    "name": template_name,
                    "language": {"code": "en"},
                    "components": [
                        {
                            "type": "header",
                            "parameters": [
                                {"type": "document", "document": {"id": media_id, "filename": filename}}
                            ],
                        },
                        {
                            "type": "body",
                            "parameters": [
                                {"type": "text", "text": bill_no_str},
                                {"type": "text", "text": date_param},
                                {"type": "text", "text": total_param},
                            ],
                        },
                    ],
                },
            }
            tpl_res = client.post(
                f"https://graph.facebook.com/v21.0/{phone_number_id}/messages",
                headers={**auth_headers, "Content-Type": "application/json"},
                json=template_payload,
            )
            tpl_json = tpl_res.json() if tpl_res.content else {}
            if tpl_res.status_code >= 400:
                err_msg = (tpl_json.get("error") or {}).get("message") or f"Template send failed ({tpl_res.status_code})"
                raise HTTPException(status_code=502, detail=err_msg)

            text_body = format_companion_text_receipt(bill, restaurant)
            txt_res = client.post(
                f"https://graph.facebook.com/v21.0/{phone_number_id}/messages",
                headers={**auth_headers, "Content-Type": "application/json"},
                json={"messaging_product": "whatsapp", "to": to_phone, "type": "text", "text": {"body": text_body}},
            )
            txt_json = txt_res.json() if txt_res.content else {}
            text_warning = None
            if txt_res.status_code >= 400:
                text_warning = (txt_json.get("error") or {}).get("message") or f"Text message status {txt_res.status_code}"

            return {
                "success": True,
                "mediaId": media_id,
                "templateMessageId": (tpl_json.get("messages") or [{}])[0].get("id"),
                "textMessageId": (txt_json.get("messages") or [{}])[0].get("id"),
                "textWarning": text_warning,
            }
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"WhatsApp dispatch error: {exc}")
