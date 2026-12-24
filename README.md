# Shelflet

[![tests](https://github.com/monou-jp/Shelflet/actions/workflows/tests.yml/badge.svg)](https://github.com/monou-jp/Shelflet/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.8%2B-blue)
![License](https://img.shields.io/badge/license-BSD--3--Clause-green)

**Shelflet** は Python 組み込みの `shelve` をベースとした、軽量データ管理 ORM です。
SQLite すら不要で、設定もゼロ。ファイル 1 つをコピーするだけで使えます。

📖 ドキュメント: https://monou-jp.github.io/Shelflet/

## 特徴

- **Python 標準ライブラリのみ**: 外部ライブラリもデータベースサーバーも不要。`shelflet.py` 1 ファイルで動作します。
- **モデル定義ベース**: 型チェック、必須・ユニーク制約、範囲・選択肢・独自バリデーション。
- **リレーション**: `ForeignKey`（自己参照・`on_delete` 指定可）、`ManyToManyField`、逆参照。
- **柔軟な検索**: `age__gte=20` のような比較演算子、チェーン可能なクエリ、並べ替え、ページネーション。
- **マルチプロセス / CGI 対応**: ファイルロックで同時書き込みや自動採番の重複を防止。`exclusive()` で読み込み→更新も安全。
- **JSON インポート・エクスポート**: バックアップやデータ移行が容易。

## こんな用途に

- レンタルサーバーの **CGI** で動く小さな Web アプリ（予約フォーム、掲示板、アクセスカウンター）
- **CLI ツール・バッチ**の設定や実行履歴の保存
- **プロトタイプ**や社内ツール、Raspberry Pi などでのちょっとしたデータ管理
- 授業・研修での **ORM の学習**

## 導入

[`shelflet.py`](https://raw.githubusercontent.com/monou-jp/Shelflet/main/shelflet.py) をダウンロードし、プロジェクトのフォルダに置くだけで使えます（Python 3.8 以降）。インストール作業や追加ライブラリは不要です。

```
my_app/
├── shelflet.py   ← ここに置く
└── app.py        ← from shelflet import Model, ...
```

## 使い方

### 1. モデルの定義

```python
from shelflet import Model, CharField, IntegerField, EmailField, ForeignKey, DateTimeField

Model.base_dir = "data"   # 保存先ディレクトリ（省略時はカレントディレクトリ）

class User(Model):
    name = CharField(required=True, max_length=50)
    email = EmailField(unique=True)
    age = IntegerField(min_value=0)
    # db_file を省略すると "user.db"（クラス名の小文字）に保存されます

class Message(Model):
    user = ForeignKey(User, backref="messages", on_delete="cascade")
    content = CharField(required=True)
    created_at = DateTimeField(auto_now_add=True)
```

### 2. データの操作

```python
# 作成と保存
alice = User.create(name="Alice", email="alice@example.com", age=30)
Message.create(user=alice, content="Hello!")

# 検索
User.where(name="Alice")                       # 等しい
User.where(age__gte=20, name__startswith="A")  # 比較演算子
User.get(email="alice@example.com")            # 1 件（無ければ None）
User.count(), User.exists(name="Bob")

# チェーン可能なクエリ
(User.query()
     .where(age__gte=20)
     .exclude(name="Bob")
     .order_by("-age", "name")
     .limit(10)
     .all())

# 逆参照
for m in alice.messages():
    print(m.content)

# 更新・削除
alice.age = 31
alice.save()
User.query().where(age__lt=18).update(age=18)
alice.delete()  # on_delete="cascade" により関連メッセージも削除
```

### 3. プロセス間で安全な更新

```python
with Product.exclusive():          # ブロックの間、他プロセスはこのモデルを読み書きできない
    p = Product.get(code="A-1")
    p.stock -= 1
    p.save()
```

### 検索で使える演算子

`exact`（省略時）, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains`, `icontains`,
`startswith`, `endswith`, `isnull`, `regex`

## 利用可能なフィールド型

| フィールド | 内容 | 主なオプション |
| --- | --- | --- |
| `CharField` / `TextField` | 文字列 | `max_length`, `min_length` |
| `EmailField` | メールアドレス | `max_length`（既定 254） |
| `IntegerField` | 整数 | `min_value`, `max_value` |
| `FloatField` | 浮動小数点数（int も可） | `min_value`, `max_value` |
| `BooleanField` | 真偽値 | |
| `DateTimeField` / `DateField` / `TimeField` | 日時・日付・時刻（ISO 文字列も可） | `min_value`, `max_value`, `auto_now`, `auto_now_add` |
| `JSONField` | dict / list など JSON 互換の値 | |
| `AutoField` | 自動採番（モデルごとに 1, 2, 3...） | |
| `ForeignKey` | 多対 1 リレーション | `backref`, `on_delete`, `null` |
| `ManyToManyField` | 多対多リレーション | `backref` |

全フィールド共通: `required`, `default`（関数も可）, `unique`, `choices`, `validators`

`on_delete`: `"cascade"`（一緒に削除）/ `"set_null"`（参照を None に）/ `"protect"`（削除を拒否）/ `None`（何もしない）

## 並列アクセスに関する仕様

- **ファイルロック**: 読み書きや自動採番の際に OS のファイルロック（Windows: `msvcrt`、その他: `fcntl`）で排他制御します。
- **マルチプロセス / CGI 対応**: リクエスト毎にプロセスが起動する環境でも、データ破損や ID の重複を防ぎます。
- **タイムアウト**: ロックを 30 秒以内に取得できない場合は `LockTimeoutError` になります（`shelflet.LOCK_TIMEOUT` で変更可）。
- **キャッシュ**: `Model.open(index=True)` で全データをメモリにキャッシュします。キャッシュ中は他プロセスの変更が反映されないため、長時間動くプロセスでは必要に応じて再度呼び出してください。

## セキュリティ上の注意

- `shelve` は内部で `pickle` を使用しています。**信頼できない第三者から受け取ったデータベースファイルは開かないでください**（任意のコードが実行される恐れがあります）。データの受け渡しには `export_json` / `import_json` を使用してください。
- データベースファイルは Web から直接アクセスできない場所（公開ディレクトリの外）に置いてください。
- 大規模データや複雑なトランザクションが必要な場合は SQLite や PostgreSQL などの利用を検討してください。

## テスト

```bash
pip install pytest
python -m pytest
```

## 変更履歴

[CHANGELOG.md](CHANGELOG.md) を参照してください。

### v1.2.0 (2026-12-23) のハイライト
- 比較演算子による検索、チェーン可能なクエリ、`get` / `count` / `exists` / `get_or_create` / `bulk_create` などを追加
- `exclusive()` によるプロセス間で安全な読み込み→更新
- `JSONField` / `EmailField`、`choices` / `validators` / `min_value` / `auto_now` などのオプション
- `on_delete="set_null"` / `"protect"`、自己参照、モデル継承
- 多数の不具合修正（**`db_file` 未指定時の保存先、`AutoField` の採番方式が変わりました**。詳細は CHANGELOG を参照）

## ライセンス

BSD 3-Clause License
