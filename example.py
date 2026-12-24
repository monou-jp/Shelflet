"""
Shelflet の使用例

    python example.py

データは一時ディレクトリに保存され、実行後に削除されます。
"""
import os
import shutil
import tempfile
from datetime import date, datetime, time

from shelflet import (
    AutoField, BooleanField, CharField, DateField, DateTimeField, EmailField, FloatField,
    ForeignKey, IntegerField, JSONField, ManyToManyField, Model, ProtectedError, TextField,
    TimeField,
)

# 保存先ディレクトリ（省略時はカレントディレクトリ）
Model.base_dir = tempfile.mkdtemp(prefix="shelflet_example_")


# ---------------------------------------------------------------
# モデル定義
# ---------------------------------------------------------------
class Timestamped(Model):
    """共通フィールドをまとめた抽象モデル（データベースは持たない）"""
    __abstract__ = True
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)


class User(Timestamped):
    name = CharField(required=True, max_length=50)
    email = EmailField(unique=True)
    age = IntegerField(min_value=0)
    db_file = "user.db"  # 省略すると "user.db"（クラス名の小文字）になります


class Group(Model):
    name = CharField(required=True)
    members = ManyToManyField(User, backref="groups")


class Message(Timestamped):
    user = ForeignKey(User, backref="messages", on_delete="cascade")
    content = CharField(required=True)


class Category(Model):
    name = CharField(required=True)
    parent = ForeignKey("self", backref="children", on_delete="cascade")  # 自己参照


class Product(Model):
    product_number = AutoField()              # 1, 2, 3 ... と自動採番
    name = CharField(required=True)
    description = TextField()
    category = ForeignKey(Category, backref="products", on_delete="protect")
    price = FloatField(min_value=0)
    stock = IntegerField(default=0, min_value=0)
    status = CharField(choices=["draft", "published"], default="draft")
    is_available = BooleanField(default=True)
    specs = JSONField(default=dict)
    release_date = DateField()
    daily_restock_time = TimeField()


# ---------------------------------------------------------------
# 基本的な CRUD とリレーション
# ---------------------------------------------------------------
print("--- 基本操作 ---")
alice = User.create(name="Alice", email="alice@example.com", age=31)
bob = User(name="Bob", email="bob@example.com", age=17).save()

Group.create(name="Team A", members=[alice, bob])
Message.create(user=alice, content="Hello!")
Message.create(user=alice, content="How are you?")

print("Alice のメッセージ:", [m.content for m in alice.messages()])
print("Alice のグループ:", [g.name for g in alice.groups()])

# ---------------------------------------------------------------
# 検索（ルックアップ / チェーン可能なクエリ）
# ---------------------------------------------------------------
print("\n--- 検索 ---")
print("20 歳以上:", [u.name for u in User.where(age__gte=20)])
print("名前に 'o' を含む:", [u.name for u in User.where(name__icontains="o")])
print("1 件取得:", User.get(email="bob@example.com"))
print("件数:", User.count(), "/ 存在確認:", User.exists(name="Carol"))

# ---------------------------------------------------------------
# 自動採番・JSONField・ページネーション
# ---------------------------------------------------------------
print("\n--- 商品 ---")
pc = Category.create(name="PC")
laptop_cat = Category.create(name="ノートPC", parent=pc)

Product.bulk_create([
    Product(name="ノートパソコン", category=laptop_cat, price=89999, stock=10,
            specs={"ram": "16GB", "ssd": "512GB"}, release_date=date.today(),
            daily_restock_time=time(9, 0)),
    Product(name="スマートフォン", price=79999.99, stock=20, status="published",
            release_date="2026-04-01"),   # ISO 形式の文字列も自動で変換されます
    Product(name="タブレット", price=49800, stock=0),
])

query = Product.query().where(price__gte=50000).order_by("-price")
print("5 万円以上（高い順）:", [(p.product_number, p.name) for p in query])
print("1 ページ目:", [p.name for p in Product.all(order_by="product_number", limit=2)])
print("2 ページ目:", [p.name for p in Product.all(order_by="product_number", limit=2, offset=2)])
print("ノートPC のスペック:", Product.get(name="ノートパソコン").specs)

# まとめて更新
updated = Product.query().where(stock=0).update(is_available=False)
print(f"在庫切れ {updated} 件を販売停止にしました")

# ---------------------------------------------------------------
# プロセス間でも安全な「読み込み → 変更 → 保存」
# ---------------------------------------------------------------
with Product.exclusive():
    item = Product.get(name="スマートフォン")
    item.stock -= 1
    item.save()
print("スマートフォンの在庫:", Product.get(name="スマートフォン").stock)

# ---------------------------------------------------------------
# バリデーションと削除時の動作
# ---------------------------------------------------------------
print("\n--- バリデーション ---")
for kwargs in ({"description": "名前なし"}, {"name": "x", "price": -1}, {"name": "x", "status": "secret"}):
    try:
        Product(**kwargs)
    except (ValueError, TypeError) as e:
        print("エラー:", e)

try:
    laptop_cat.delete()   # 商品から参照されているので削除できない（on_delete="protect"）
except ProtectedError as e:
    print("削除不可:", e)

alice.delete()  # on_delete="cascade" により Alice のメッセージも削除される
print("残りのメッセージ数:", Message.count())

# ---------------------------------------------------------------
# JSON エクスポート / インポート
# ---------------------------------------------------------------
print("\n--- JSON ---")
path = os.path.join(Model.base_dir, "products.json")
Product.export_json(path)
count = Product.import_json(path, clear=True)
print(f"{count} 件をインポートしました:", [p.name for p in Product.all(order_by="product_number")])

# 後片付け
shutil.rmtree(Model.base_dir, ignore_errors=True)
print("\n完了しました。", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
