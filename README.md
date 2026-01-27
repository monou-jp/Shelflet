# Shelflet

**Shelflet** は Python 組み込みの `shelve` をベースとした、軽量データ管理ORMです。SQLiteすら不要で、設定もゼロ。シンプルに始めたい開発者のために作られました。

## 特徴

- **Python標準ライブラリのみ**: 外部データベースサーバーの設置不要。
- **モデル定義ベース**: バリデーション、リレーション、自動採番に対応。
- **多彩なフィールド型**: 文字列、数値、日付、外部キー、多対多など。
- **マルチプロセス/CGI対応**: ファイルロック機構 (`msvcrt` または `fcntl`) により、CGI環境でも安全。
- **JSONインポート・エクスポート**: データの移行が容易。

## インストール

```bash
pip install shelflet
```
※現在は開発中のため、ファイルを直接コピーして使用してください。

## 使い方

### 1. モデルの定義

```python
from shelflet import Model, CharField, ForeignKey, AutoField

class User(Model):
    name = CharField(required=True)
    db_file = "user.db"  # 保存先ファイル名

class Message(Model):
    user = ForeignKey(User, backref="messages", on_delete="cascade")
    content = CharField(required=True)
    db_file = "msg.db"

# 初期化（インデックスの構築）
User.open(index=True)
Message.open(index=True)
```

### 2. データの操作

```python
# 作成と保存
alice = User(name="Alice")
alice.save()

# 検索
users = User.where(name="Alice")
all_users = User.all()

# 外部キーと逆参照
msg = Message(user=alice, content="Hello!")
msg.save()

for m in alice.messages():
    print(m.content)

# 削除
alice.delete() # on_delete="cascade" により関連メッセージも削除されます
```

## 利用可能なフィールド型

- `CharField`: 短い文字列
- `TextField`: 長い文字列
- `IntegerField`: 整数
- `FloatField`: 浮動小数点数
- `BooleanField`: 真偽値
- `DateTimeField` / `DateField` / `TimeField`: 日時・日付・時刻
- `AutoField`: 自動採番（1, 2, 3...）
- `ForeignKey`: 多対1リレーション
- `ManyToManyField`: 多対多リレーション

## 並列アクセスに関する仕様

Shelfletは、複数のスレッドやプロセスからの同時アクセスに対して安全に動作するように設計されています。

- **ファイルロック**: データベースの読み書きや自動採番 (`AutoField`) の際に、OSレベルのファイルロックを使用して排他制御を行っています。
- **マルチプロセス/CGI対応**: これにより、CGIのようにリクエスト毎にプロセスが起動する環境でも、データ破損やIDの重複を防ぎます。

## 変更履歴

### v1.1.0 (2026-01-27)
- **マルチプロセス/CGI対応**: ファイルロック機構の導入。
- **自動採番の改善**: `AutoField` がプロセスを跨いで安全に動作するよう修正。
- **バリデーションの強化**: 日付型や数値型の厳密なチェックを追加。

### v1.0.0
- 初版リリース。
- 基本的なORM機能を実装。

## ライセンス

BSD 3-Clause License
