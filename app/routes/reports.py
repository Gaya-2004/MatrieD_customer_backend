from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, desc, or_, and_
from datetime import datetime, timedelta
import json
from ..db import SessionLocal
from ..models.order import Order, OrderItem
from ..models.menu import MenuItem, MenuCategory
from ..models.restaurant import Restaurant
from ..models.customer import Customer
from ..models.user import User
from ..models.operations import Expense, RefundRecord, TaxConfig
from ..utils.dependencies import get_current_user
from ..utils.roles import require_role, resolve_restaurant_id

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _resolve_ist_date_range(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
):
    now_ist = datetime.utcnow() + timedelta(hours=5, minutes=30)
    today_ist = now_ist.date()

    if start_date and end_date:
        try:
            start_target = datetime.strptime(start_date, "%Y-%m-%d").date()
            end_target = datetime.strptime(end_date, "%Y-%m-%d").date()
            if end_target < start_target:
                start_target, end_target = end_target, start_target
            start_of_day = datetime(start_target.year, start_target.month, start_target.day)
            end_of_day = datetime(end_target.year, end_target.month, end_target.day) + timedelta(days=1)
            display_date = (
                start_target.strftime("%d/%m/%Y")
                if start_target == end_target
                else f"{start_target.strftime('%d/%m/%Y')} to {end_target.strftime('%d/%m/%Y')}"
            )
            return start_of_day - timedelta(hours=5, minutes=30), end_of_day - timedelta(hours=5, minutes=30), display_date, start_target, end_target
        except ValueError:
            pass

    if period:
        p = period.strip().lower()
        if p == "weekly":
            start_target = today_ist - timedelta(days=today_ist.weekday())
            end_target = today_ist
            start_of_day = datetime(start_target.year, start_target.month, start_target.day)
            end_of_day = datetime(end_target.year, end_target.month, end_target.day) + timedelta(days=1)
            return start_of_day - timedelta(hours=5, minutes=30), end_of_day - timedelta(hours=5, minutes=30), f"{start_target.strftime('%d/%m/%Y')} to {end_target.strftime('%d/%m/%Y')}", start_target, end_target
        if p == "monthly":
            start_target = today_ist.replace(day=1)
            end_target = today_ist
            start_of_day = datetime(start_target.year, start_target.month, start_target.day)
            end_of_day = datetime(end_target.year, end_target.month, end_target.day) + timedelta(days=1)
            return start_of_day - timedelta(hours=5, minutes=30), end_of_day - timedelta(hours=5, minutes=30), f"{start_target.strftime('%d/%m/%Y')} to {end_target.strftime('%d/%m/%Y')}", start_target, end_target
        if p == "yearly":
            start_target = today_ist.replace(month=1, day=1)
            end_target = today_ist
            start_of_day = datetime(start_target.year, start_target.month, start_target.day)
            end_of_day = datetime(end_target.year, end_target.month, end_target.day) + timedelta(days=1)
            return start_of_day - timedelta(hours=5, minutes=30), end_of_day - timedelta(hours=5, minutes=30), f"{start_target.strftime('%d/%m/%Y')} to {end_target.strftime('%d/%m/%Y')}", start_target, end_target

    if date and date.lower() == "all":
        start_target = datetime(2020, 1, 1).date()
        end_target = today_ist + timedelta(days=2)
        return datetime(2020, 1, 1), datetime.utcnow() + timedelta(days=2), "All Dates", start_target, end_target

    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").date()
        except ValueError:
            target_date = today_ist
    else:
        target_date = today_ist

    start_of_day = datetime(target_date.year, target_date.month, target_date.day)
    end_of_day = start_of_day + timedelta(days=1)
    return (
        start_of_day - timedelta(hours=5, minutes=30),
        end_of_day - timedelta(hours=5, minutes=30),
        target_date.strftime("%d/%m/%Y"),
        target_date,
        target_date,
    )


def _restaurant_meta(restaurant: Restaurant | None, restaurant_id: int | None) -> dict:
    if restaurant:
        return {
            "id": restaurant.id,
            "name": restaurant.name,
            "address": restaurant.address or "",
            "phone": restaurant.phone or "",
            "gstin": restaurant.gst_number or "",
            "tax_rate": float(restaurant.tax_rate or 0.0),
        }
    return {
        "id": restaurant_id,
        "name": "All Restaurants (Platform)" if restaurant_id is None else f"Restaurant #{restaurant_id}",
        "address": "",
        "phone": "",
        "gstin": "",
        "tax_rate": 0.0,
    }


@router.get("/api/v1/reports")
def get_reports(
    restaurant_id: int | None = None,
    period: str | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    restaurant_id = resolve_restaurant_id(user, restaurant_id)

    now_utc = datetime.utcnow()
    now_ist = now_utc + timedelta(hours=5, minutes=30)
    today_ist = datetime(now_ist.year, now_ist.month, now_ist.day)
    today_start = today_ist - timedelta(hours=5, minutes=30)
    week_start = today_start - timedelta(days=now_ist.weekday())
    month_start = datetime(now_ist.year, now_ist.month, 1) - timedelta(hours=5, minutes=30)
    year_start = datetime(now_ist.year, 1, 1) - timedelta(hours=5, minutes=30)

    paid_condition = and_(
        Order.status != "CANCELLED",
        or_(
            func.lower(Order.payment_status) == "paid",
            Order.status.in_(["SERVED", "COMPLETED", "DELIVERED"]),
        ),
    )

    def get_revenue(start_dt=None, end_dt=None):
        q = db.query(func.sum(Order.total_amount)).filter(paid_condition)
        if restaurant_id is not None:
            q = q.filter(Order.restaurant_id == restaurant_id)
        if start_dt:
            q = q.filter(Order.created_at >= start_dt)
        if end_dt:
            q = q.filter(Order.created_at < end_dt)
        return float(q.scalar() or 0.0)

    today_rev = get_revenue(today_start)
    week_rev = get_revenue(week_start)
    month_rev = get_revenue(month_start)
    year_rev = get_revenue(year_start)

    def calculate_change(current, previous):
        if previous > 0:
            pct = ((current - previous) / previous) * 100
            return f"+{pct:.1f}%" if pct >= 0 else f"{pct:.1f}%"
        return "+0.0%" if current == 0 else "+100.0%"

    yesterday_start = today_start - timedelta(days=1)
    yesterday_rev = get_revenue(yesterday_start, today_start)
    today_change = calculate_change(today_rev, yesterday_rev)

    last_week_start = week_start - timedelta(days=7)
    last_week_rev = get_revenue(last_week_start, week_start)
    week_change = calculate_change(week_rev, last_week_rev)

    if now_ist.month == 1:
        last_month_ist = datetime(now_ist.year - 1, 12, 1)
    else:
        last_month_ist = datetime(now_ist.year, now_ist.month - 1, 1)
    last_month_start = last_month_ist - timedelta(hours=5, minutes=30)
    last_month_rev = get_revenue(last_month_start, month_start)
    month_change = calculate_change(month_rev, last_month_rev)

    base_q = db.query(Order).filter(paid_condition)
    if restaurant_id is not None:
        base_q = base_q.filter(Order.restaurant_id == restaurant_id)

    all_orders_count = base_q.count()
    total_rev_all_time = get_revenue()
    avg_order_value = total_rev_all_time / all_orders_count if all_orders_count > 0 else 0.0

    today_orders = base_q.filter(Order.created_at >= today_start).count()
    today_avg = today_rev / today_orders if today_orders > 0 else 0.0
    yesterday_orders = base_q.filter(Order.created_at >= yesterday_start, Order.created_at < today_start).count()
    yesterday_avg = yesterday_rev / yesterday_orders if yesterday_orders > 0 else 0.0
    avg_order_change = calculate_change(today_avg, yesterday_avg)
    orders_change = calculate_change(today_orders, yesterday_orders)

    # Weekly chart
    chart_data = []
    for i in range(6, -1, -1):
        day_date = today_start - timedelta(days=i)
        next_day = day_date + timedelta(days=1)
        day_rev = get_revenue(day_date, next_day)
        chart_data.append({"name": (day_date + timedelta(hours=5, minutes=30)).strftime("%a"), "revenue": day_rev})

    # Payment Methods
    pm_query = db.query(Order.payment_method, func.sum(Order.total_amount)).filter(paid_condition)
    if restaurant_id is not None:
        pm_query = pm_query.filter(Order.restaurant_id == restaurant_id)
    payment_methods = pm_query.group_by(Order.payment_method).all()

    pm_totals: dict[str, float] = {}
    for pm, amount in payment_methods:
        method = pm if pm else "Cash"
        pm_totals[method] = pm_totals.get(method, 0.0) + float(amount or 0.0)
    for dm in ["UPI", "Cash", "Card", "Wallet"]:
        pm_totals.setdefault(dm, 0.0)
    payment_data = sorted(
        [{"name": k, "value": round(v, 2)} for k, v in pm_totals.items()],
        key=lambda x: x["value"],
        reverse=True,
    )

    # Top Items (strictly restaurant-scoped)
    top_items_query = db.query(
        OrderItem.menu_item_id, func.sum(OrderItem.quantity).label("total_qty")
    ).join(Order).filter(paid_condition)
    if restaurant_id is not None:
        top_items_query = top_items_query.filter(Order.restaurant_id == restaurant_id)
    top_items = top_items_query.group_by(OrderItem.menu_item_id).order_by(desc("total_qty")).limit(4).all()

    top_items_data = []
    for item_id, qty in top_items:
        menu_q = db.query(MenuItem).filter(MenuItem.id == item_id)
        if restaurant_id is not None:
            menu_q = menu_q.filter(MenuItem.restaurant_id == restaurant_id)
        menu_item = menu_q.first()
        if menu_item:
            item_rev_query = db.query(func.sum(OrderItem.price * OrderItem.quantity)).join(Order).filter(
                OrderItem.menu_item_id == item_id,
                paid_condition,
            )
            if restaurant_id is not None:
                item_rev_query = item_rev_query.filter(Order.restaurant_id == restaurant_id)
            rev_val = float(item_rev_query.scalar() or 0.0)
            top_items_data.append({"name": menu_item.name, "orders": qty, "revenue": rev_val})

    # Order Breakdown
    dine_in_count = base_q.filter(
        or_(
            func.upper(Order.order_type).like("%DINE%"),
            and_(Order.order_type.is_(None), Order.table_id.isnot(None)),
        )
    ).count()
    delivery_count = base_q.filter(
        or_(
            func.upper(Order.order_type).like("%DELIV%"),
            Order.delivery_address_id.isnot(None),
        )
    ).count()
    takeaway_count = base_q.filter(
        or_(
            func.upper(Order.order_type).like("%TAKE%"),
            and_(Order.order_type.is_(None), Order.table_id.is_(None), Order.delivery_address_id.is_(None)),
        )
    ).count()

    total_breakdown = dine_in_count + takeaway_count + delivery_count
    order_breakdown = [
        {"name": "Dine-in", "value": dine_in_count},
        {"name": "Takeaway", "value": takeaway_count},
        {"name": "Delivery", "value": delivery_count},
    ]

    # Expenses, Refunds, Cancelled Orders, and Taxes (strictly scoped)
    exp_q = db.query(func.sum(Expense.amount))
    ref_q = db.query(func.count(RefundRecord.id), func.sum(RefundRecord.amount))
    canc_q = db.query(func.count(Order.id), func.sum(Order.total_amount)).filter(Order.status == "CANCELLED")
    tax_q = db.query(func.sum(Order.gst_amount)).filter(paid_condition)
    if restaurant_id is not None:
        exp_q = exp_q.filter(Expense.restaurant_id == restaurant_id)
        ref_q = ref_q.filter(RefundRecord.restaurant_id == restaurant_id)
        canc_q = canc_q.filter(Order.restaurant_id == restaurant_id)
        tax_q = tax_q.filter(Order.restaurant_id == restaurant_id)

    expenses_total = float(exp_q.scalar() or 0.0)
    ref_row = ref_q.first()
    refunds_count = int(ref_row[0] or 0) if ref_row else 0
    refunds_total = float(ref_row[1] or 0.0) if ref_row else 0.0
    canc_row = canc_q.first()
    cancelled_count = int(canc_row[0] or 0) if canc_row else 0
    cancelled_amount = float(canc_row[1] or 0.0) if canc_row else 0.0
    tax_collected = float(tax_q.scalar() or 0.0)

    # Category-wise sales (strictly scoped to restaurant_id & period)
    from ..models.menu import MenuCategory
    p_norm = (period or "weekly").strip().lower()
    cat_start = (
        today_start if p_norm == "daily"
        else month_start if p_norm == "monthly"
        else year_start if p_norm == "yearly"
        else week_start
    )
    cat_q = (
        db.query(
            MenuCategory.name.label("cat_name"),
            func.sum(OrderItem.quantity).label("qty"),
            func.sum(OrderItem.quantity * OrderItem.price).label("rev"),
        )
        .join(MenuItem, OrderItem.menu_item_id == MenuItem.id)
        .outerjoin(MenuCategory, MenuItem.category_id == MenuCategory.id)
        .join(Order, OrderItem.order_id == Order.id)
        .filter(paid_condition, Order.created_at >= cat_start)
    )
    if restaurant_id is not None:
        cat_q = cat_q.filter(Order.restaurant_id == restaurant_id)
    cat_rows = cat_q.group_by(MenuCategory.name).order_by(desc("rev")).all()
    category_sales_data = [
        {"name": r[0] or "Uncategorized", "qty": int(r[1] or 0), "revenue": round(float(r[2] or 0.0), 2)}
        for r in cat_rows
    ]

    # Global owner-level overview ONLY when SUPER_ADMIN explicitly queries platform-wide (restaurant_id is None)
    top_hotels_data = []
    all_hotels_stats = {}
    if user.role == "SUPER_ADMIN" and restaurant_id is None:
        all_hotels_query = (
            db.query(
                Order.restaurant_id,
                func.sum(Order.total_amount).label("rev"),
                func.count(Order.id).label("cnt"),
            )
            .filter(paid_condition)
            .group_by(Order.restaurant_id)
            .order_by(desc("rev"))
            .all()
        )
        for idx, (r_id, rev, cnt) in enumerate(all_hotels_query):
            all_hotels_stats[r_id] = {"revenue": rev or 0, "orders": cnt or 0}
            if idx < 5:
                r = db.query(Restaurant).filter(Restaurant.id == r_id).first()
                if r:
                    top_hotels_data.append(
                        {
                            "id": r.id,
                            "name": r.name,
                            "city": r.address or "",
                            "revenue": rev or 0,
                            "orders": cnt,
                        }
                    )

    restaurant = (
        db.query(Restaurant).filter(Restaurant.id == restaurant_id).first()
        if restaurant_id is not None
        else None
    )

    return {
        "restaurant_id": restaurant_id,
        "restaurant_name": restaurant.name if restaurant else None,
        "summary": {
            "today_revenue": {"value": today_rev, "change": today_change},
            "today_orders": {"value": today_orders, "change": orders_change},
            "weekly_revenue": {"value": week_rev, "change": week_change},
            "monthly_revenue": {"value": month_rev, "change": month_change},
            "yearly_revenue": {"value": year_rev, "change": "+0.0%"},
            "avg_order_value": {"value": avg_order_value, "change": avg_order_change},
            "expenses_total": round(expenses_total, 2),
            "refunds_total": round(refunds_total, 2),
            "cancelled_orders": cancelled_count,
            "cancelled_amount": round(cancelled_amount, 2),
            "tax_collected": round(tax_collected, 2),
            "net_profit": round(total_rev_all_time - expenses_total - refunds_total, 2),
            "restaurant_name": restaurant.name if restaurant else None,
        },
        "chart_data": chart_data,
        "payment_methods": payment_data,
        "top_items": top_items_data,
        "category_sales": category_sales_data,
        "expenses_total": round(expenses_total, 2),
        "refunds_count": refunds_count,
        "refunds_amount": round(refunds_total, 2),
        "cancelled_orders_count": cancelled_count,
        "cancelled_amount": round(cancelled_amount, 2),
        "tax_collected": round(tax_collected, 2),
        "net_profit": round(total_rev_all_time - expenses_total - refunds_total, 2),
        "top_hotels": top_hotels_data,
        "all_hotels_stats": all_hotels_stats,
        "order_breakdown": order_breakdown,
        "total_orders": total_breakdown,
    }


@router.get("/api/v1/reports/hourly")
def get_hourly_report(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    restaurant_id = resolve_restaurant_id(user, restaurant_id)

    utc_start, utc_end, display_date, _, _ = _resolve_ist_date_range(date, start_date, end_date, period)

    paid_condition = and_(
        Order.status != "CANCELLED",
        or_(
            func.lower(Order.payment_status) == "paid",
            Order.status.in_(["SERVED", "COMPLETED", "DELIVERED"]),
        ),
    )

    q = db.query(Order).filter(
        Order.created_at >= utc_start,
        Order.created_at < utc_end,
        paid_condition,
    )
    if restaurant_id is not None:
        q = q.filter(Order.restaurant_id == restaurant_id)

    orders = q.order_by(Order.id.asc()).all()

    timeline = []
    total_sales = 0.0
    buckets = {h: 0.0 for h in range(24)}
    for o in orders:
        local_time = o.created_at + timedelta(hours=5, minutes=30)
        buckets[local_time.hour] += o.total_amount or 0.0
        total_sales += o.total_amount or 0.0

    for h in sorted(buckets.keys()):
        start_ampm = "AM" if h < 12 else "PM"
        start_h = h if h <= 12 else h - 12
        if start_h == 0:
            start_h = 12
        end_h_raw = h + 1
        end_ampm = "AM" if end_h_raw < 12 or end_h_raw == 24 else "PM"
        end_h = end_h_raw if end_h_raw <= 12 else end_h_raw - 12
        if end_h == 0:
            end_h = 12
        timeline.append({"time": f"{start_h} {start_ampm} To {end_h} {end_ampm}", "sales": buckets[h]})

    starting_bill = None
    ending_bill = None
    if orders:
        first, last = orders[0], orders[-1]
        first_local = first.created_at + timedelta(hours=5, minutes=30)
        last_local = last.created_at + timedelta(hours=5, minutes=30)
        first_no = first.bill_no or first.branch_order_id or first.id
        last_no = last.bill_no or last.branch_order_id or last.id
        starting_bill = {"no": first_no, "time": first_local.strftime("%I:%M:%S %p")}
        ending_bill = {"no": last_no, "time": last_local.strftime("%I:%M:%S %p")}

    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first() if restaurant_id is not None else None

    return {
        "restaurant_id": restaurant_id,
        "date": display_date,
        "starting_bill": starting_bill,
        "ending_bill": ending_bill,
        "timeline": timeline,
        "total_sales": round(total_sales, 2),
        "restaurant": _restaurant_meta(restaurant, restaurant_id),
    }


@router.get("/api/v1/reports/items")
def get_item_wise_report(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    restaurant_id = resolve_restaurant_id(user, restaurant_id)

    utc_start, utc_end, display_date, _, _ = _resolve_ist_date_range(date, start_date, end_date, period)

    paid_condition = and_(
        Order.status != "CANCELLED",
        or_(
            func.lower(Order.payment_status) == "paid",
            Order.status.in_(["SERVED", "COMPLETED", "DELIVERED"]),
        ),
    )

    q = (
        db.query(Order)
        .options(joinedload(Order.items).joinedload(OrderItem.menu_item).joinedload(MenuItem.category))
        .filter(
            Order.created_at >= utc_start,
            Order.created_at < utc_end,
            paid_condition,
        )
    )
    if restaurant_id is not None:
        q = q.filter(Order.restaurant_id == restaurant_id)

    orders = q.order_by(Order.id.asc()).all()

    total_sales = 0.0
    total_tax = 0.0
    item_aggregates = {}
    category_aggregates = {}

    for o in orders:
        total_sales += o.total_amount or 0.0
        total_tax += o.gst_amount or 0.0
        for item in o.items:
            if not item.menu_item:
                continue
            name = item.menu_item.name
            rate = float(item.price or item.menu_item.price or 0.0)
            key = (name, rate)
            if key not in item_aggregates:
                item_aggregates[key] = {"qty": 0, "amount": 0.0}
            item_aggregates[key]["qty"] += item.quantity
            item_aggregates[key]["amount"] += item.quantity * rate

            cat_name = item.menu_item.category.name if item.menu_item.category else "Uncategorized"
            if cat_name not in category_aggregates:
                category_aggregates[cat_name] = {"qty": 0, "amount": 0.0}
            category_aggregates[cat_name]["qty"] += item.quantity
            category_aggregates[cat_name]["amount"] += item.quantity * rate

    items_list = [
        {"name": name, "rate": rate, "qty": data["qty"], "amount": round(data["amount"], 2)}
        for (name, rate), data in item_aggregates.items()
    ]
    items_list.sort(key=lambda x: x["amount"], reverse=True)

    category_sales = [
        {"category": cname, "qty": cdata["qty"], "amount": round(cdata["amount"], 2)}
        for cname, cdata in category_aggregates.items()
    ]
    category_sales.sort(key=lambda x: x["amount"], reverse=True)

    starting_bill = None
    ending_bill = None
    if orders:
        first, last = orders[0], orders[-1]
        first_local = first.created_at + timedelta(hours=5, minutes=30)
        last_local = last.created_at + timedelta(hours=5, minutes=30)
        first_no = first.bill_no or first.branch_order_id or first.id
        last_no = last.bill_no or last.branch_order_id or last.id
        starting_bill = {"no": first_no, "time": first_local.strftime("%I:%M:%S %p")}
        ending_bill = {"no": last_no, "time": last_local.strftime("%I:%M:%S %p")}

    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first() if restaurant_id is not None else None
    half_tax = round(total_tax / 2.0, 2)

    return {
        "restaurant_id": restaurant_id,
        "date": display_date,
        "starting_bill": starting_bill,
        "ending_bill": ending_bill,
        "items": items_list,
        "category_sales": category_sales,
        "total_sales": round(total_sales, 2),
        "cgst": half_tax,
        "sgst": half_tax,
        "tax_collected": round(total_tax, 2),
        "actual_sales": round(total_sales, 2),
        "restaurant": _restaurant_meta(restaurant, restaurant_id),
    }


def _build_sales_report(
    db: Session,
    user,
    restaurant_id: int | None,
    date: str | None,
    start_date: str | None,
    end_date: str | None,
    source_filter: str = "ALL",
    period: str | None = None,
):
    require_role(user, ["HOTEL_ADMIN", "ADMIN", "MANAGER", "SUPER_ADMIN", "CASHIER"])
    restaurant_id = resolve_restaurant_id(user, restaurant_id)

    utc_start, utc_end, display_date, start_d, end_d = _resolve_ist_date_range(date, start_date, end_date, period)

    cashier_cond = Order.order_source == "CASHIER_POS"
    mobile_cond = or_(
        Order.order_source == "CUSTOMER_APP",
        Order.order_source.is_(None),
        Order.order_source != "CASHIER_POS",
    )

    q = (
        db.query(Order)
        .options(joinedload(Order.items).joinedload(OrderItem.menu_item).joinedload(MenuItem.category))
        .filter(Order.created_at >= utc_start, Order.created_at < utc_end)
    )

    if source_filter == "MOBILE":
        q = q.filter(mobile_cond)
    elif source_filter == "CASHIER":
        q = q.filter(cashier_cond)

    # STRICT restaurant isolation — NEVER fall back to unfiltered orders if count == 0
    if restaurant_id is not None:
        q = q.filter(Order.restaurant_id == restaurant_id)

    all_orders = q.order_by(Order.created_at.asc()).all()

    paid_orders = [
        o
        for o in all_orders
        if o.status != "CANCELLED"
        and ((o.payment_status or "").lower() == "paid" or o.status in ["SERVED", "COMPLETED", "DELIVERED"])
    ]
    cancelled_orders = [o for o in all_orders if o.status == "CANCELLED"]

    # Batch resolve customer names
    customer_phones = {o.customer_phone.strip() for o in all_orders if o.customer_phone and o.customer_phone.strip()}
    customer_map = {}
    if customer_phones:
        phone_variants = set(customer_phones)
        for p in customer_phones:
            digits = "".join(filter(str.isdigit, p))
            if len(digits) >= 10:
                phone_variants.add(digits[-10:])
                phone_variants.add(f"+91{digits[-10:]}")
                phone_variants.add(f"+91 {digits[-10:]}")
        cust_records = db.query(Customer).filter(Customer.phone.in_(phone_variants)).all()
        for c in cust_records:
            if c.phone and c.name:
                customer_map[c.phone.strip()] = c.name
                digits = "".join(filter(str.isdigit, c.phone))
                if len(digits) >= 10:
                    customer_map[digits[-10:]] = c.name

    # Aggregation
    total_sales = 0.0
    cashier_sales = 0.0
    mobile_sales = 0.0
    cashier_orders_count = 0
    mobile_orders_count = 0
    tax_collected = 0.0
    discount_total = 0.0

    total_orders = len(paid_orders)
    item_aggregates = {}
    category_aggregates = {}
    payment_method_totals = {"Cash": 0.0, "UPI": 0.0, "Card": 0.0, "Wallet": 0.0}
    hourly_buckets = {h: 0.0 for h in range(24)}

    order_type_breakdown = {
        "DINE_IN": {"count": 0, "sales": 0.0},
        "TAKEAWAY": {"count": 0, "sales": 0.0},
        "DELIVERY": {"count": 0, "sales": 0.0},
    }

    for o in paid_orders:
        amount = float(o.total_amount or 0.0)
        total_sales += amount
        tax_collected += float(o.gst_amount or 0.0)
        discount_total += float(o.discount_amount or 0.0)

        pm = (o.payment_method or "Cash").strip()
        pm_norm = "UPI" if pm.upper() == "UPI" else ("Card" if pm.lower() == "card" else ("Cash" if pm.lower() == "cash" else pm))
        payment_method_totals[pm_norm] = payment_method_totals.get(pm_norm, 0.0) + amount

        is_cashier_order = getattr(o, "order_source", None) == "CASHIER_POS"
        if is_cashier_order:
            cashier_sales += amount
            cashier_orders_count += 1
        else:
            mobile_sales += amount
            mobile_orders_count += 1

        local_time = o.created_at + timedelta(hours=5, minutes=30)
        hourly_buckets[local_time.hour] += amount

        raw_type = (o.order_type or "").upper().replace(" ", "_").replace("-", "_")
        if "DELIV" in raw_type or o.delivery_address_id is not None or (hasattr(o, "delivery_address_snapshot") and o.delivery_address_snapshot is not None):
            otype = "DELIVERY"
        elif "TAKE" in raw_type or o.table_id is None or str(o.table_id).lower() == "takeaway":
            otype = "TAKEAWAY"
        else:
            otype = "DINE_IN"

        if otype not in order_type_breakdown:
            order_type_breakdown[otype] = {"count": 0, "sales": 0.0}
        order_type_breakdown[otype]["count"] += 1
        order_type_breakdown[otype]["sales"] += amount

        for item in o.items:
            if not item.menu_item:
                continue
            name = item.menu_item.name
            rate = float(item.price or item.menu_item.price or 0.0)
            key = (name, rate)
            if key not in item_aggregates:
                item_aggregates[key] = {"qty": 0, "amount": 0.0}
            item_aggregates[key]["qty"] += item.quantity
            item_aggregates[key]["amount"] += item.quantity * rate

            cat_name = item.menu_item.category.name if item.menu_item.category else "Uncategorized"
            if cat_name not in category_aggregates:
                category_aggregates[cat_name] = {"qty": 0, "amount": 0.0}
            category_aggregates[cat_name]["qty"] += item.quantity
            category_aggregates[cat_name]["amount"] += item.quantity * rate

    # Expenses & Refunds strictly scoped to restaurant_id and date window
    exp_q = db.query(Expense).filter(Expense.expense_date >= start_d, Expense.expense_date <= end_d)
    ref_q = db.query(RefundRecord).filter(RefundRecord.created_at >= utc_start, RefundRecord.created_at < utc_end)
    if restaurant_id is not None:
        exp_q = exp_q.filter(Expense.restaurant_id == restaurant_id)
        ref_q = ref_q.filter(RefundRecord.restaurant_id == restaurant_id)

    expenses_rows = exp_q.all()
    refunds_rows = ref_q.all()
    expenses_total = sum(float(e.amount or 0.0) for e in expenses_rows)
    refunds_total = sum(float(rf.amount or 0.0) for rf in refunds_rows)

    user_ids = {o.user_id for o in all_orders if getattr(o, "user_id", None)}
    user_map = {}
    if user_ids:
        for u in db.query(User).filter(User.id.in_(user_ids)).all():
            user_map[u.id] = u.name

    orders_list = []
    for o in all_orders:
        placed_by_name = user_map.get(o.user_id) if o.user_id else None
        amount = float(o.total_amount or 0.0)
        local_time = o.created_at + timedelta(hours=5, minutes=30)

        is_cashier_order = getattr(o, "order_source", None) == "CASHIER_POS"
        source_key = "CASHIER" if is_cashier_order else "MOBILE"
        source_badge = "(C)" if is_cashier_order else "(M)"
        source_label = "(C) Cashier" if is_cashier_order else "(M) Mobile"

        raw_type = (o.order_type or "").upper().replace(" ", "_").replace("-", "_")
        if "DELIV" in raw_type or o.delivery_address_id is not None or (hasattr(o, "delivery_address_snapshot") and o.delivery_address_snapshot is not None):
            otype = "DELIVERY"
        elif "TAKE" in raw_type or o.table_id is None or str(o.table_id).lower() == "takeaway":
            otype = "TAKEAWAY"
        else:
            otype = "DINE_IN"

        raw_phone = (o.customer_phone or "").strip()
        digits = "".join(filter(str.isdigit, raw_phone))
        cust_name = getattr(o, "customer_name", None) or customer_map.get(raw_phone)
        if not cust_name and len(digits) >= 10:
            cust_name = customer_map.get(digits[-10:])
        if not cust_name and o.delivery_address_snapshot:
            try:
                snap = json.loads(o.delivery_address_snapshot) if isinstance(o.delivery_address_snapshot, str) else o.delivery_address_snapshot
                if isinstance(snap, dict) and snap.get("contact_name"):
                    cust_name = snap["contact_name"]
            except Exception:
                pass
        if not cust_name:
            cust_name = "Walk-in Guest" if is_cashier_order else "Guest"

        order_items = []
        summary_items = []
        for it in o.items:
            iname = it.menu_item.name if it.menu_item else "Item"
            iqty = it.quantity or 1
            iprice = float(it.price or (it.menu_item.price if it.menu_item else 0.0))
            order_items.append({"name": iname, "quantity": iqty, "rate": iprice, "amount": round(iqty * iprice, 2)})
            summary_items.append(f"{iname} x{iqty}")

        orders_list.append(
            {
                "id": o.id,
                "restaurant_id": o.restaurant_id,
                "order_id": f"ORD-{str(o.id).zfill(6)}",
                "bill_no": o.bill_no,
                "branch_order_id": getattr(o, "branch_order_id", None),
                "table_number": getattr(o, "table_id", None),
                "source": source_key,
                "source_badge": source_badge,
                "source_label": source_label,
                "customer_name": cust_name,
                "customer_phone": raw_phone,
                "order_type": otype,
                "status": o.status or "CONFIRMED",
                "payment_status": o.payment_status or ("Paid" if o.status in ["SERVED", "COMPLETED", "DELIVERED"] else "Pending"),
                "payment_method": o.payment_method or ("Cash" if is_cashier_order else "UPI"),
                "total_amount": round(amount, 2),
                "gst_amount": round(float(o.gst_amount or 0.0), 2),
                "discount_amount": round(float(o.discount_amount or 0.0), 2),
                "date": local_time.strftime("%d/%m/%Y"),
                "time": local_time.strftime("%I:%M:%S %p"),
                "date_time": local_time.strftime("%d/%m/%Y, %I:%M %p"),
                "created_at": local_time.isoformat(),
                "placed_by_user_id": o.user_id,
                "placed_by_name": placed_by_name,
                "items_count": sum(it["quantity"] for it in order_items),
                "items_summary": ", ".join(summary_items) if summary_items else "No items",
                "items": order_items,
            }
        )

    orders_list_sorted = sorted(orders_list, key=lambda x: x["id"], reverse=True)

    items_list = [
        {"name": name, "rate": rate, "qty": data["qty"], "amount": round(data["amount"], 2)}
        for (name, rate), data in item_aggregates.items()
    ]
    items_list.sort(key=lambda x: x["amount"], reverse=True)

    category_sales = [
        {"category": cname, "qty": cdata["qty"], "amount": round(cdata["amount"], 2)}
        for cname, cdata in category_aggregates.items()
    ]
    category_sales.sort(key=lambda x: x["amount"], reverse=True)

    timeline = []
    for h in sorted(hourly_buckets.keys()):
        start_ampm = "AM" if h < 12 else "PM"
        start_h = h if h <= 12 else h - 12
        if start_h == 0:
            start_h = 12
        end_h_raw = h + 1
        end_ampm = "AM" if end_h_raw < 12 or end_h_raw == 24 else "PM"
        end_h = end_h_raw if end_h_raw <= 12 else end_h_raw - 12
        if end_h == 0:
            end_h = 12
        timeline.append({"time": f"{start_h} {start_ampm} To {end_h} {end_ampm}", "sales": hourly_buckets[h]})

    starting_order = None
    ending_order = None
    target_boundary_orders = paid_orders if paid_orders else all_orders
    if target_boundary_orders:
        first, last = target_boundary_orders[0], target_boundary_orders[-1]
        first_local = first.created_at + timedelta(hours=5, minutes=30)
        last_local = last.created_at + timedelta(hours=5, minutes=30)
        first_is_c = getattr(first, "order_source", None) == "CASHIER_POS"
        last_is_c = getattr(last, "order_source", None) == "CASHIER_POS"
        starting_order = {
            "id": f"ORD-{str(first.id).zfill(6)}",
            "time": first_local.strftime("%I:%M:%S %p"),
            "phone": first.customer_phone,
            "source": "CASHIER" if first_is_c else "MOBILE",
            "source_badge": "(C)" if first_is_c else "(M)",
        }
        ending_order = {
            "id": f"ORD-{str(last.id).zfill(6)}",
            "time": last_local.strftime("%I:%M:%S %p"),
            "phone": last.customer_phone,
            "source": "CASHIER" if last_is_c else "MOBILE",
            "source_badge": "(C)" if last_is_c else "(M)",
        }

    restaurant = db.query(Restaurant).filter(Restaurant.id == restaurant_id).first() if restaurant_id is not None else None
    order_type_counts = {k: v["count"] for k, v in order_type_breakdown.items()}

    return {
        "restaurant_id": restaurant_id,
        "date": display_date,
        "report_type": source_filter,
        "total_sales": round(total_sales, 2),
        "cashier_sales": round(cashier_sales, 2),
        "mobile_sales": round(mobile_sales, 2),
        "total_orders": total_orders,
        "cashier_orders_count": cashier_orders_count,
        "mobile_orders_count": mobile_orders_count,
        "cancelled_orders_count": len(cancelled_orders),
        "cancelled_amount": round(sum(float(o.total_amount or 0.0) for o in cancelled_orders), 2),
        "refunds_count": len(refunds_rows),
        "refunds_amount": round(refunds_total, 2),
        "expenses_count": len(expenses_rows),
        "expenses_total": round(expenses_total, 2),
        "tax_collected": round(tax_collected, 2),
        "discount_total": round(discount_total, 2),
        "net_profit": round(total_sales - expenses_total - refunds_total, 2),
        "payment_methods": {k: round(v, 2) for k, v in payment_method_totals.items()},
        "starting_order": starting_order,
        "ending_order": ending_order,
        "items": items_list,
        "category_sales": category_sales,
        "timeline": timeline,
        "order_type_breakdown": order_type_breakdown,
        "order_type_counts": order_type_counts,
        "orders": orders_list_sorted,
        "restaurant": _restaurant_meta(restaurant, restaurant_id),
    }


@router.get("/api/v1/reports/mobile-app")
def get_mobile_app_report(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _build_sales_report(db, user, restaurant_id, date, start_date, end_date, source_filter="MOBILE", period=period)


@router.get("/api/v1/reports/cashier")
def get_cashier_report(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _build_sales_report(db, user, restaurant_id, date, start_date, end_date, source_filter="CASHIER", period=period)


@router.get("/api/v1/reports/total-sales")
def get_total_sales_report(
    date: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    period: str | None = None,
    restaurant_id: int | None = None,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _build_sales_report(db, user, restaurant_id, date, start_date, end_date, source_filter="TOTAL", period=period)
