from datetime import datetime, date
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from ..db import SessionLocal
from ..models.operations import Expense, TaxConfig, DiscountConfig, KOTTicket, RefundRecord
from ..models.order import Order
from ..models.restaurant import Restaurant
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id, require_restaurant_access

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# ── Schemas ──────────────────────────────────────────────────────────────────

class ExpenseCreate(BaseModel):
    restaurant_id: Optional[int] = None
    category: str = "General"
    title: str
    amount: float
    payment_method: str = "Cash"
    expense_date: Optional[str] = None
    notes: Optional[str] = None


class ExpenseUpdate(BaseModel):
    category: Optional[str] = None
    title: Optional[str] = None
    amount: Optional[float] = None
    payment_method: Optional[str] = None
    expense_date: Optional[str] = None
    notes: Optional[str] = None


class TaxConfigCreate(BaseModel):
    restaurant_id: Optional[int] = None
    name: str
    rate: float
    tax_type: str = "GST"
    is_default: bool = False
    is_active: bool = True


class TaxConfigUpdate(BaseModel):
    name: Optional[str] = None
    rate: Optional[float] = None
    tax_type: Optional[str] = None
    is_default: Optional[bool] = None
    is_active: Optional[bool] = None


class DiscountConfigCreate(BaseModel):
    restaurant_id: Optional[int] = None
    code: str
    description: Optional[str] = None
    discount_type: str = "PERCENT"
    value: float
    min_order_amount: float = 0.0
    max_discount_amount: Optional[float] = None
    is_active: bool = True


class DiscountConfigUpdate(BaseModel):
    code: Optional[str] = None
    description: Optional[str] = None
    discount_type: Optional[str] = None
    value: Optional[float] = None
    min_order_amount: Optional[float] = None
    max_discount_amount: Optional[float] = None
    is_active: Optional[bool] = None


class DiscountValidateRequest(BaseModel):
    restaurant_id: Optional[int] = None
    code: str
    subtotal: float


class RefundCreate(BaseModel):
    order_id: int
    amount: float
    reason: Optional[str] = None
    payment_method: str = "Cash"


# ── Expenses ─────────────────────────────────────────────────────────────────

@router.get("/api/v1/expenses")
def list_expenses(
    restaurant_id: int | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    q = db.query(Expense)
    if effective_rid is not None:
        q = q.filter(Expense.restaurant_id == effective_rid)
    if start_date:
        try:
            q = q.filter(Expense.expense_date >= datetime.strptime(start_date, "%Y-%m-%d").date())
        except ValueError:
            pass
    if end_date:
        try:
            q = q.filter(Expense.expense_date <= datetime.strptime(end_date, "%Y-%m-%d").date())
        except ValueError:
            pass

    rows = q.order_by(Expense.expense_date.desc(), Expense.id.desc()).all()
    return [
        {
            "id": r.id,
            "restaurant_id": r.restaurant_id,
            "category": r.category,
            "title": r.title,
            "amount": float(r.amount),
            "payment_method": r.payment_method,
            "expense_date": r.expense_date.isoformat() if r.expense_date else None,
            "notes": r.notes,
            "created_by": r.created_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.post("/api/v1/expenses")
def create_expense(
    data: ExpenseCreate,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    target_rid = resolve_restaurant_id(
        user, data.restaurant_id if data.restaurant_id is not None else restaurant_id
    )
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")
    if data.amount <= 0:
        raise HTTPException(status_code=400, detail="Expense amount must be positive")

    exp_date = date.today()
    if data.expense_date:
        try:
            exp_date = datetime.strptime(data.expense_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid expense_date format (YYYY-MM-DD)")

    exp = Expense(
        restaurant_id=target_rid,
        category=(data.category or "General").strip(),
        title=data.title.strip(),
        amount=float(data.amount),
        payment_method=(data.payment_method or "Cash").strip(),
        expense_date=exp_date,
        notes=data.notes,
        created_by=user.id,
    )
    db.add(exp)
    db.commit()
    db.refresh(exp)
    return {
        "id": exp.id,
        "restaurant_id": exp.restaurant_id,
        "category": exp.category,
        "title": exp.title,
        "amount": float(exp.amount),
        "payment_method": exp.payment_method,
        "expense_date": exp.expense_date.isoformat(),
        "notes": exp.notes,
    }


@router.patch("/api/v1/expenses/{expense_id}")
def update_expense(
    expense_id: int,
    data: ExpenseUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    exp = db.query(Expense).filter(Expense.id == expense_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found")
    require_restaurant_access(user, exp.restaurant_id)

    upd = data.model_dump(exclude_unset=True)
    if "amount" in upd and upd["amount"] is not None and upd["amount"] <= 0:
        raise HTTPException(status_code=400, detail="Expense amount must be positive")
    if "expense_date" in upd and upd["expense_date"]:
        try:
            upd["expense_date"] = datetime.strptime(upd["expense_date"], "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid expense_date format (YYYY-MM-DD)")

    for k, v in upd.items():
        setattr(exp, k, v)
    db.commit()
    db.refresh(exp)
    return {
        "id": exp.id,
        "restaurant_id": exp.restaurant_id,
        "category": exp.category,
        "title": exp.title,
        "amount": float(exp.amount),
        "payment_method": exp.payment_method,
        "expense_date": exp.expense_date.isoformat(),
        "notes": exp.notes,
    }


@router.delete("/api/v1/expenses/{expense_id}", status_code=204)
def delete_expense(
    expense_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    exp = db.query(Expense).filter(Expense.id == expense_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="Expense not found")
    require_restaurant_access(user, exp.restaurant_id)
    db.delete(exp)
    db.commit()
    return None


# ── Tax Configurations ───────────────────────────────────────────────────────

@router.get("/api/v1/taxes")
def list_taxes(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER", "WAITER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    q = db.query(TaxConfig)
    if effective_rid is not None:
        q = q.filter(TaxConfig.restaurant_id == effective_rid)
    rows = q.order_by(TaxConfig.is_default.desc(), TaxConfig.id.asc()).all()
    return [
        {
            "id": t.id,
            "restaurant_id": t.restaurant_id,
            "name": t.name,
            "rate": float(t.rate),
            "tax_type": t.tax_type,
            "is_default": t.is_default,
            "is_active": t.is_active,
        }
        for t in rows
    ]


@router.post("/api/v1/taxes")
def create_tax(
    data: TaxConfigCreate,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    target_rid = resolve_restaurant_id(
        user, data.restaurant_id if data.restaurant_id is not None else restaurant_id
    )
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")
    if data.rate < 0 or data.rate > 100:
        raise HTTPException(status_code=400, detail="Tax rate must be between 0 and 100")

    if data.is_default:
        db.query(TaxConfig).filter(TaxConfig.restaurant_id == target_rid).update({"is_default": False})
        rest = db.query(Restaurant).filter(Restaurant.id == target_rid).first()
        if rest:
            rest.tax_rate = float(data.rate)

    tax = TaxConfig(
        restaurant_id=target_rid,
        name=data.name.strip(),
        rate=float(data.rate),
        tax_type=data.tax_type.strip().upper(),
        is_default=data.is_default,
        is_active=data.is_active,
    )
    db.add(tax)
    db.commit()
    db.refresh(tax)
    return {
        "id": tax.id,
        "restaurant_id": tax.restaurant_id,
        "name": tax.name,
        "rate": float(tax.rate),
        "tax_type": tax.tax_type,
        "is_default": tax.is_default,
        "is_active": tax.is_active,
    }


@router.patch("/api/v1/taxes/{tax_id}")
def update_tax(
    tax_id: int,
    data: TaxConfigUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    tax = db.query(TaxConfig).filter(TaxConfig.id == tax_id).first()
    if not tax:
        raise HTTPException(status_code=404, detail="Tax configuration not found")
    require_restaurant_access(user, tax.restaurant_id)

    upd = data.model_dump(exclude_unset=True)
    if "rate" in upd and upd["rate"] is not None and (upd["rate"] < 0 or upd["rate"] > 100):
        raise HTTPException(status_code=400, detail="Tax rate must be between 0 and 100")
    if upd.get("is_default"):
        db.query(TaxConfig).filter(TaxConfig.restaurant_id == tax.restaurant_id).update({"is_default": False})
        rest = db.query(Restaurant).filter(Restaurant.id == tax.restaurant_id).first()
        if rest:
            rest.tax_rate = float(upd.get("rate", tax.rate))

    for k, v in upd.items():
        setattr(tax, k, v)
    db.commit()
    db.refresh(tax)
    return {
        "id": tax.id,
        "restaurant_id": tax.restaurant_id,
        "name": tax.name,
        "rate": float(tax.rate),
        "tax_type": tax.tax_type,
        "is_default": tax.is_default,
        "is_active": tax.is_active,
    }


@router.delete("/api/v1/taxes/{tax_id}", status_code=204)
def delete_tax(
    tax_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    tax = db.query(TaxConfig).filter(TaxConfig.id == tax_id).first()
    if not tax:
        raise HTTPException(status_code=404, detail="Tax configuration not found")
    require_restaurant_access(user, tax.restaurant_id)
    db.delete(tax)
    db.commit()
    return None


# ── Discounts ────────────────────────────────────────────────────────────────

@router.get("/api/v1/discounts")
def list_discounts(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    q = db.query(DiscountConfig)
    if effective_rid is not None:
        q = q.filter(DiscountConfig.restaurant_id == effective_rid)
    rows = q.order_by(DiscountConfig.id.desc()).all()
    return [
        {
            "id": d.id,
            "restaurant_id": d.restaurant_id,
            "code": d.code,
            "description": d.description,
            "discount_type": d.discount_type,
            "value": float(d.value),
            "min_order_amount": float(d.min_order_amount or 0.0),
            "max_discount_amount": d.max_discount_amount,
            "is_active": d.is_active,
        }
        for d in rows
    ]


@router.post("/api/v1/discounts")
def create_discount(
    data: DiscountConfigCreate,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    target_rid = resolve_restaurant_id(
        user, data.restaurant_id if data.restaurant_id is not None else restaurant_id
    )
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")

    code_clean = data.code.strip().upper()
    if not code_clean:
        raise HTTPException(status_code=400, detail="Discount code is required")
    if data.value <= 0:
        raise HTTPException(status_code=400, detail="Discount value must be positive")

    existing = (
        db.query(DiscountConfig)
        .filter(DiscountConfig.restaurant_id == target_rid, DiscountConfig.code == code_clean)
        .first()
    )
    if existing:
        raise HTTPException(status_code=400, detail=f"Discount code '{code_clean}' already exists for this restaurant")

    disc = DiscountConfig(
        restaurant_id=target_rid,
        code=code_clean,
        description=data.description,
        discount_type=(data.discount_type or "PERCENT").upper(),
        value=float(data.value),
        min_order_amount=float(data.min_order_amount or 0.0),
        max_discount_amount=data.max_discount_amount,
        is_active=data.is_active,
    )
    db.add(disc)
    db.commit()
    db.refresh(disc)
    return {
        "id": disc.id,
        "restaurant_id": disc.restaurant_id,
        "code": disc.code,
        "description": disc.description,
        "discount_type": disc.discount_type,
        "value": float(disc.value),
        "min_order_amount": float(disc.min_order_amount),
        "max_discount_amount": disc.max_discount_amount,
        "is_active": disc.is_active,
    }


@router.patch("/api/v1/discounts/{discount_id}")
def update_discount(
    discount_id: int,
    data: DiscountConfigUpdate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    disc = db.query(DiscountConfig).filter(DiscountConfig.id == discount_id).first()
    if not disc:
        raise HTTPException(status_code=404, detail="Discount not found")
    require_restaurant_access(user, disc.restaurant_id)

    upd = data.model_dump(exclude_unset=True)
    if "code" in upd and upd["code"]:
        upd["code"] = upd["code"].strip().upper()
    if "discount_type" in upd and upd["discount_type"]:
        upd["discount_type"] = upd["discount_type"].strip().upper()

    for k, v in upd.items():
        setattr(disc, k, v)
    db.commit()
    db.refresh(disc)
    return {
        "id": disc.id,
        "restaurant_id": disc.restaurant_id,
        "code": disc.code,
        "discount_type": disc.discount_type,
        "value": float(disc.value),
        "is_active": disc.is_active,
    }


@router.delete("/api/v1/discounts/{discount_id}", status_code=204)
def delete_discount(
    discount_id: int,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    disc = db.query(DiscountConfig).filter(DiscountConfig.id == discount_id).first()
    if not disc:
        raise HTTPException(status_code=404, detail="Discount not found")
    require_restaurant_access(user, disc.restaurant_id)
    db.delete(disc)
    db.commit()
    return None


@router.post("/api/v1/discounts/validate")
def validate_discount(
    data: DiscountValidateRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    target_rid = resolve_restaurant_id(user, data.restaurant_id)
    if not target_rid:
        raise HTTPException(status_code=400, detail="restaurant_id is required")

    disc = (
        db.query(DiscountConfig)
        .filter(
            DiscountConfig.restaurant_id == target_rid,
            DiscountConfig.code == data.code.strip().upper(),
            DiscountConfig.is_active == True,
        )
        .first()
    )
    if not disc:
        raise HTTPException(status_code=404, detail="Discount code not found for this restaurant")

    if data.subtotal < float(disc.min_order_amount or 0.0):
        raise HTTPException(
            status_code=400,
            detail=f"Minimum order amount is {disc.min_order_amount}",
        )

    if disc.discount_type == "FLAT":
        amount = min(float(disc.value), float(data.subtotal))
    else:
        amount = float(data.subtotal) * (float(disc.value) / 100.0)
        if disc.max_discount_amount is not None:
            amount = min(amount, float(disc.max_discount_amount))

    return {
        "valid": True,
        "restaurant_id": target_rid,
        "code": disc.code,
        "discount_amount": round(amount, 2),
    }


# ── KOT Tickets ──────────────────────────────────────────────────────────────

@router.get("/api/v1/kots")
def list_kots(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER", "WAITER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    q = db.query(KOTTicket)
    if effective_rid is not None:
        q = q.filter(KOTTicket.restaurant_id == effective_rid)
    rows = q.order_by(KOTTicket.id.desc()).limit(200).all()
    return [
        {
            "id": k.id,
            "restaurant_id": k.restaurant_id,
            "order_id": k.order_id,
            "kot_number": k.kot_number,
            "token_number": k.token_number,
            "status": k.status,
            "notes": k.notes,
            "printed_at": k.printed_at.isoformat() if k.printed_at else None,
            "created_at": k.created_at.isoformat() if k.created_at else None,
        }
        for k in rows
    ]


# ── Refunds ──────────────────────────────────────────────────────────────────

@router.get("/api/v1/refunds")
def list_refunds(
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    effective_rid = resolve_restaurant_id(user, restaurant_id)

    q = db.query(RefundRecord)
    if effective_rid is not None:
        q = q.filter(RefundRecord.restaurant_id == effective_rid)
    rows = q.order_by(RefundRecord.id.desc()).all()
    return [
        {
            "id": r.id,
            "restaurant_id": r.restaurant_id,
            "order_id": r.order_id,
            "amount": float(r.amount),
            "reason": r.reason,
            "payment_method": r.payment_method,
            "status": r.status,
            "processed_by": r.processed_by,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]


@router.post("/api/v1/refunds")
def create_refund(
    data: RefundCreate,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN"])
    order = db.query(Order).filter(Order.id == data.order_id).first()
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    require_restaurant_access(user, order.restaurant_id)
    if data.amount <= 0 or data.amount > float(order.total_amount or 0.0):
        raise HTTPException(status_code=400, detail="Refund amount must be between 0 and order total")

    refund = RefundRecord(
        restaurant_id=order.restaurant_id,
        order_id=order.id,
        amount=float(data.amount),
        reason=data.reason,
        payment_method=data.payment_method,
        status="COMPLETED",
        processed_by=user.id,
    )
    order.payment_status = "Refunded"
    db.add(refund)
    db.commit()
    db.refresh(refund)
    return {
        "id": refund.id,
        "restaurant_id": refund.restaurant_id,
        "order_id": refund.order_id,
        "amount": float(refund.amount),
        "reason": refund.reason,
        "status": refund.status,
    }
