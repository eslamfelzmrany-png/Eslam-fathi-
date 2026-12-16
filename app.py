import os
import csv
import io
from datetime import date, datetime
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, flash, Response, abort
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from sqlalchemy import func, and_

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "CHANGE-THIS-SECRET-KEY-BEFORE-DEPLOYMENT")
app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL", "sqlite:///warehouse.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    full_name = db.Column(db.String(140), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="store", nullable=False)
    active = db.Column(db.Boolean, default=True)
    def set_password(self, password): self.password_hash = generate_password_hash(password)
    def check_password(self, password): return check_password_hash(self.password_hash, password)

class Warehouse(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(140), nullable=False)
    location = db.Column(db.String(180), default="")
    active = db.Column(db.Boolean, default=True)

class Item(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(60), unique=True, nullable=False)
    name = db.Column(db.String(180), nullable=False)
    category = db.Column(db.String(100), default="")
    base_unit = db.Column(db.String(30), default="وحدة")
    conversion_rate = db.Column(db.Float, default=1.0)
    min_stock = db.Column(db.Float, default=0)
    active = db.Column(db.Boolean, default=True)

class Movement(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    doc_no = db.Column(db.String(80), nullable=False)
    movement_type = db.Column(db.String(20), nullable=False)  # IN / OUT / TRANSFER
    movement_date = db.Column(db.Date, nullable=False, default=date.today)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False)
    warehouse_id = db.Column(db.Integer, db.ForeignKey("warehouse.id"), nullable=False)
    lot_code = db.Column(db.String(80), default="")
    expiry_date = db.Column(db.Date, nullable=True)
    quantity = db.Column(db.Float, nullable=False)
    unit = db.Column(db.String(30), default="")
    conversion_rate = db.Column(db.Float, default=1.0)
    base_quantity = db.Column(db.Float, nullable=False)
    party = db.Column(db.String(180), default="")
    notes = db.Column(db.Text, default="")
    transfer_group = db.Column(db.String(80), default="")
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    item = db.relationship("Item")
    warehouse = db.relationship("Warehouse")
    creator = db.relationship("User")

class Audit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), nullable=False)
    action = db.Column(db.String(180), nullable=False)
    details = db.Column(db.Text, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

@login_manager.user_loader
def load_user(user_id): return db.session.get(User, int(user_id))

def role_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated: return login_manager.unauthorized()
            if current_user.role not in roles: abort(403)
            return fn(*args, **kwargs)
        return wrapped
    return deco

def audit(action, details=""):
    db.session.add(Audit(username=current_user.username, action=action, details=details))

def current_stock(item_id=None, warehouse_id=None):
    q = db.session.query(
        Movement.item_id, Movement.warehouse_id, Movement.lot_code,
        func.coalesce(func.sum(
            db.case(
                (Movement.movement_type == "IN", Movement.base_quantity),
                (Movement.movement_type == "OUT", -Movement.base_quantity),
                else_=0
            )
        ), 0).label("balance")
    ).group_by(Movement.item_id, Movement.warehouse_id, Movement.lot_code)
    if item_id: q = q.filter(Movement.item_id == item_id)
    if warehouse_id: q = q.filter(Movement.warehouse_id == warehouse_id)
    return q.all()

def stock_for(item_id, warehouse_id, lot_code=None):
    q = db.session.query(func.coalesce(func.sum(
        db.case((Movement.movement_type == "IN", Movement.base_quantity),
                (Movement.movement_type == "OUT", -Movement.base_quantity), else_=0)
    ), 0)).filter(Movement.item_id == item_id, Movement.warehouse_id == warehouse_id)
    if lot_code is not None: q = q.filter(Movement.lot_code == lot_code)
    return float(q.scalar() or 0)

@app.context_processor
def inject_globals():
    return {"today": date.today().isoformat()}

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = User.query.filter_by(username=request.form.get("username","").strip()).first()
        if u and u.active and u.check_password(request.form.get("password","")):
            login_user(u)
            return redirect(url_for("dashboard"))
        flash("بيانات الدخول غير صحيحة أو الحساب موقوف.", "danger")
    return render_template("login.html")

@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))

@app.route("/")
@login_required
def dashboard():
    items = Item.query.filter_by(active=True).count()
    warehouses = Warehouse.query.filter_by(active=True).count()
    movements = Movement.query.count()
    balances = current_stock()
    total_qty = sum(max(0, float(r.balance or 0)) for r in balances)
    low = []
    for item in Item.query.filter_by(active=True).all():
        bal = sum(stock_for(item.id, w.id) for w in Warehouse.query.all())
        if item.min_stock and bal <= item.min_stock: low.append((item, bal))
    recent = Movement.query.order_by(Movement.id.desc()).limit(8).all()
    return render_template("dashboard.html", items=items, warehouses=warehouses,
                           movements=movements, total_qty=total_qty, low=low, recent=recent)

@app.route("/items", methods=["GET","POST"])
@login_required
@role_required("admin","store")
def items():
    if request.method == "POST":
        code=request.form.get("code","").strip()
        name=request.form.get("name","").strip()
        if not code or not name: flash("كود الصنف والاسم مطلوبان.", "danger")
        elif Item.query.filter_by(code=code).first(): flash("كود الصنف مستخدم بالفعل.", "danger")
        else:
            item=Item(code=code,name=name,category=request.form.get("category",""),
                      base_unit=request.form.get("base_unit","وحدة"),
                      conversion_rate=float(request.form.get("conversion_rate") or 1),
                      min_stock=float(request.form.get("min_stock") or 0))
            db.session.add(item); audit("إضافة صنف", f"{code} - {name}"); db.session.commit()
            flash("تم حفظ الصنف.", "success"); return redirect(url_for("items"))
    rows=Item.query.order_by(Item.name).all()
    return render_template("items.html", rows=rows)

@app.route("/warehouses", methods=["GET","POST"])
@login_required
@role_required("admin","store")
def warehouses():
    if request.method == "POST":
        code=request.form.get("code","").strip(); name=request.form.get("name","").strip()
        if not code or not name: flash("كود واسم المخزن مطلوبان.", "danger")
        elif Warehouse.query.filter_by(code=code).first(): flash("كود المخزن مستخدم.", "danger")
        else:
            db.session.add(Warehouse(code=code,name=name,location=request.form.get("location","")))
            audit("إضافة مخزن",f"{code} - {name}"); db.session.commit()
            flash("تم حفظ المخزن.","success"); return redirect(url_for("warehouses"))
    return render_template("warehouses.html", rows=Warehouse.query.order_by(Warehouse.name).all())

def add_movement(doc_no, typ, mdate, item, warehouse, qty, unit, rate, lot, expiry, party, notes, group=""):
    base_qty = qty * rate
    db.session.add(Movement(doc_no=doc_no,movement_type=typ,movement_date=mdate,
        item_id=item.id,warehouse_id=warehouse.id,quantity=qty,unit=unit,
        conversion_rate=rate,base_quantity=base_qty,lot_code=lot or "",
        expiry_date=expiry,party=party or "",notes=notes or "",transfer_group=group,
        created_by=current_user.id))

@app.route("/movement/<kind>", methods=["GET","POST"])
@login_required
@role_required("admin","store")
def movement(kind):
    if kind not in ("in","out"): abort(404)
    if request.method == "POST":
        try:
            doc=request.form["doc_no"].strip()
            item=db.session.get(Item,int(request.form["item_id"]))
            wh=db.session.get(Warehouse,int(request.form["warehouse_id"]))
            qty=float(request.form["quantity"]); rate=float(request.form.get("rate") or 1)
            mdate=date.fromisoformat(request.form.get("movement_date") or date.today().isoformat())
            expiry=date.fromisoformat(request.form["expiry_date"]) if request.form.get("expiry_date") else None
            if not doc or not item or not wh or qty<=0 or rate<=0: raise ValueError("راجع رقم المستند والصنف والمخزن والكمية والمعدل.")
            lot=request.form.get("lot_code","").strip()
            if kind=="out":
                # Keep batch balances traceable: if stock is batch-coded, require selecting a batch.
                coded_batches = db.session.query(Movement.lot_code).filter(
                    Movement.item_id==item.id, Movement.warehouse_id==wh.id,
                    Movement.lot_code!="").distinct().count()
                if coded_batches and not lot:
                    raise ValueError("الصنف له تشغيلات؛ أدخل رقم التشغيلة المراد الصرف منها حتى يظل رصيد كل تشغيلة صحيحًا.")
                available=stock_for(item.id,wh.id,lot if lot else None)
                if qty*rate > available + 1e-9: raise ValueError(f"الرصيد غير كافٍ. المتاح بالوحدة الأساسية: {available:g}")
            typ="IN" if kind=="in" else "OUT"
            add_movement(doc,typ,mdate,item,wh,qty,request.form.get("unit") or item.base_unit,
                         rate,lot,expiry,request.form.get("party"),request.form.get("notes"))
            audit("إذن إضافة" if kind=="in" else "إذن صرف",f"{doc} | {item.code} | {qty:g}")
            db.session.commit(); flash("تم تسجيل الحركة بنجاح.","success"); return redirect(url_for("movement",kind=kind))
        except Exception as e:
            db.session.rollback(); flash(str(e),"danger")
    return render_template("movement.html", kind=kind, items=Item.query.filter_by(active=True).order_by(Item.name).all(),
                           warehouses=Warehouse.query.filter_by(active=True).order_by(Warehouse.name).all())

@app.route("/transfer", methods=["GET","POST"])
@login_required
@role_required("admin","store")
def transfer():
    if request.method=="POST":
        try:
            doc=request.form["doc_no"].strip(); item=db.session.get(Item,int(request.form["item_id"]))
            src=db.session.get(Warehouse,int(request.form["source_id"])); dst=db.session.get(Warehouse,int(request.form["dest_id"]))
            qty=float(request.form["quantity"]); rate=float(request.form.get("rate") or 1); lot=request.form.get("lot_code","").strip()
            mdate=date.fromisoformat(request.form.get("movement_date") or date.today().isoformat())
            if not doc or not item or not src or not dst or src.id==dst.id or qty<=0 or rate<=0: raise ValueError("راجع بيانات التحويل.")
            if qty*rate > stock_for(item.id,src.id,lot if lot else None)+1e-9: raise ValueError("الرصيد غير كافٍ في مخزن الصرف.")
            group=f"TR-{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}"
            add_movement(doc,"OUT",mdate,item,src,qty,item.base_unit,rate,lot,None,"تحويل إلى "+dst.name,request.form.get("notes"),group)
            add_movement(doc,"IN",mdate,item,dst,qty,item.base_unit,rate,lot,None,"تحويل من "+src.name,request.form.get("notes"),group)
            audit("تحويل بين المخازن",f"{doc} | {src.name} إلى {dst.name} | {item.code} | {qty:g}")
            db.session.commit(); flash("تم التحويل بنجاح.","success"); return redirect(url_for("transfer"))
        except Exception as e: db.session.rollback(); flash(str(e),"danger")
    return render_template("transfer.html",items=Item.query.filter_by(active=True).all(),
                           warehouses=Warehouse.query.filter_by(active=True).all())

@app.route("/balances")
@login_required
def balances():
    rows=[]
    for item in Item.query.order_by(Item.name).all():
        for wh in Warehouse.query.order_by(Warehouse.name).all():
            lots=db.session.query(Movement.lot_code,func.max(Movement.expiry_date),
                func.sum(db.case((Movement.movement_type=="IN",Movement.base_quantity),
                    (Movement.movement_type=="OUT",-Movement.base_quantity),else_=0)).label("bal")
                ).filter(Movement.item_id==item.id,Movement.warehouse_id==wh.id
                ).group_by(Movement.lot_code).all()
            for lot, exp, bal in lots:
                if abs(float(bal or 0))>1e-9: rows.append((item,wh,lot,exp,float(bal)))
    return render_template("balances.html",rows=rows)

@app.route("/transactions")
@login_required
def transactions():
    q=Movement.query
    if request.args.get("item"): q=q.filter(Movement.item_id==int(request.args["item"]))
    if request.args.get("warehouse"): q=q.filter(Movement.warehouse_id==int(request.args["warehouse"]))
    if request.args.get("from"): q=q.filter(Movement.movement_date>=date.fromisoformat(request.args["from"]))
    if request.args.get("to"): q=q.filter(Movement.movement_date<=date.fromisoformat(request.args["to"]))
    rows=q.order_by(Movement.movement_date.desc(),Movement.id.desc()).limit(1000).all()
    return render_template("transactions.html",rows=rows,items=Item.query.all(),warehouses=Warehouse.query.all())

@app.route("/export/balances.csv")
@login_required
def export_balances():
    output=io.StringIO(); writer=csv.writer(output)
    writer.writerow(["كود الصنف","الصنف","المخزن","التشغيلة","الصلاحية","الرصيد بالوحدة الأساسية"])
    for item,wh,lot,exp,bal in _balance_rows():
        writer.writerow([item.code,item.name,wh.name,lot,exp.isoformat() if exp else "",bal])
    return Response("\ufeff"+output.getvalue(),mimetype="text/csv; charset=utf-8",
                     headers={"Content-Disposition":"attachment; filename=warehouse_balances.csv"})

def _balance_rows():
    rows=[]
    for item in Item.query.all():
        for wh in Warehouse.query.all():
            lots=db.session.query(Movement.lot_code,func.max(Movement.expiry_date),
                func.sum(db.case((Movement.movement_type=="IN",Movement.base_quantity),
                    (Movement.movement_type=="OUT",-Movement.base_quantity),else_=0)).label("bal")
                ).filter(Movement.item_id==item.id,Movement.warehouse_id==wh.id
                ).group_by(Movement.lot_code).all()
            for lot,exp,bal in lots:
                if abs(float(bal or 0))>1e-9: rows.append((item,wh,lot,exp,float(bal)))
    return rows

@app.route("/users", methods=["GET","POST"])
@login_required
@role_required("admin")
def users():
    if request.method=="POST":
        username=request.form.get("username","").strip()
        password=request.form.get("password","")
        if not username or len(password)<8: flash("اسم المستخدم مطلوب وكلمة المرور 8 أحرف على الأقل.","danger")
        elif User.query.filter_by(username=username).first(): flash("اسم المستخدم موجود.","danger")
        else:
            u=User(username=username,full_name=request.form.get("full_name","").strip(),
                   role=request.form.get("role","store"))
            u.set_password(password); db.session.add(u); audit("إنشاء مستخدم",username); db.session.commit()
            flash("تم إنشاء المستخدم.","success"); return redirect(url_for("users"))
    return render_template("users.html",rows=User.query.order_by(User.username).all())

@app.route("/users/<int:user_id>/password", methods=["POST"])
@login_required
@role_required("admin")
def reset_password(user_id):
    u=db.session.get(User,user_id)
    if not u: abort(404)
    pw=request.form.get("password","")
    if len(pw)<8: flash("كلمة المرور يجب ألا تقل عن 8 أحرف.","danger")
    else:
        u.set_password(pw); audit("تغيير كلمة مرور",u.username); db.session.commit(); flash("تم تغيير كلمة المرور.","success")
    return redirect(url_for("users"))

@app.route("/profile/password", methods=["GET","POST"])
@login_required
def change_own_password():
    if request.method=="POST":
        old=request.form.get("old_password",""); new=request.form.get("new_password","")
        if not current_user.check_password(old): flash("كلمة المرور الحالية غير صحيحة.","danger")
        elif len(new)<8: flash("كلمة المرور الجديدة يجب ألا تقل عن 8 أحرف.","danger")
        else:
            current_user.set_password(new); audit("تغيير كلمة المرور الشخصية"); db.session.commit()
            flash("تم تغيير كلمة المرور.","success"); return redirect(url_for("dashboard"))
    return render_template("password.html")

@app.route("/audit")
@login_required
@role_required("admin")
def audit_log():
    return render_template("audit.html",rows=Audit.query.order_by(Audit.id.desc()).limit(500).all())

@app.errorhandler(403)
def forbidden(e): return render_template("error.html",message="ليس لديك صلاحية لفتح هذه الصفحة."),403
@app.errorhandler(404)
def not_found(e): return render_template("error.html",message="الصفحة غير موجودة."),404

with app.app_context():
    db.create_all()
    if not User.query.filter_by(username="admin").first():
        admin=User(username="admin",full_name="مدير النظام",role="admin")
        admin.set_password("ChangeMe123!")
        db.session.add(admin); db.session.commit()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST","127.0.0.1"), port=int(os.environ.get("PORT","5000")), debug=False)
