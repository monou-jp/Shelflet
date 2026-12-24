# Changelog

このプロジェクトの主な変更点を記録します。
形式は [Keep a Changelog](https://keepachangelog.com/ja/1.1.0/) に、バージョン番号は [Semantic Versioning](https://semver.org/lang/ja/) に従います。

## [1.2.0] - 2026-12-23

### 追加
- **比較演算子による検索（ルックアップ）**: `where(age__gte=20, name__icontains="a")` のように
  `exact` / `ne` / `gt` / `gte` / `lt` / `lte` / `in` / `not_in` / `contains` / `icontains` /
  `startswith` / `endswith` / `isnull` / `regex` を指定可能に。日付フィールドは ISO 形式の文字列でも比較できます。
- **チェーン可能なクエリ `Model.query()`**: `where` / `exclude` / `filter` / `order_by`（複数キー）/
  `limit` / `offset` を連結し、`all` / `first` / `get` / `count` / `exists` / `values` / `update` / `delete` で評価。
- **便利メソッド**: `Model.get()`, `first()`, `count()`, `exists()`, `exclude()`, `create()`,
  `get_or_create()`, `bulk_create()`, `refresh()`。
- **`Model.exclusive()`**: ブロックの間データベースをロックし続け、「読み込み → 変更 → 保存」を
  プロセス間でも安全に行えるコンテキストマネージャ。
- **新フィールド**: `JSONField`（dict / list を保存）、`EmailField`。
- **フィールドオプション**: 全フィールド共通の `choices` / `validators`、
  `IntegerField` / `FloatField` の `min_value` / `max_value`、`CharField` の `min_length`、
  `DateTimeField` の `auto_now` / `auto_now_add`、`default` に関数を指定可能に。
- **`on_delete` の拡充**: `"set_null"`（参照を None に）、`"protect"`（参照があれば削除不可・`ProtectedError`）。
- **自己参照・前方参照**: `ForeignKey("self")` や `ForeignKey("ClassName")` のように文字列で参照先を指定可能に。
- **モデルの継承**: 親モデルのフィールドを継承。`__abstract__ = True` で保存先を持たない共通モデルを定義可能に。
- **モデル単位の検証フック** `Model.clean()`、全体検証 `full_clean()`。
- **例外クラス**: `ShelfletError`, `FieldError`, `ProtectedError`, `DoesNotExist`,
  `MultipleObjectsReturned`, `LockTimeoutError`。
- `import_json(path, clear=True)` でインポート前に既存データを削除。インポートは全件検証後にまとめて保存し、件数を返す。
- ロック待ちのタイムアウト設定 `shelflet.LOCK_TIMEOUT`（既定 30 秒）。
- `shelflet.__version__`、GitHub Actions による Windows / macOS / Linux でのテスト。

### 変更
- **`db_file` 未指定時の保存先を `<クラス名の小文字>.db` に変更**。従来は全モデルが `data.db` を共有して
  データが混ざっていました。既存の `data.db` が見つかった場合は警告を表示します。
  旧来の挙動を維持するには `db_file = "data.db"` を明示してください。
- **`AutoField` の採番をモデル・フィールドごとに独立**させました（従来は全モデルで 1 つのカウンターを共有）。
  カウンターは `<db_file>.counter` に保存され、初回は既存データの最大値から再開するため重複は発生しません。
  旧カウンターファイル `autofield_counter.dat` は使用されなくなりました（削除して構いません）。
- `ForeignKey` / `ManyToManyField` の参照先を**アクセス時に遅延ロード**するようにし、一覧取得時の
  ファイルオープン回数を大幅に削減しました。
- インデックスキャッシュ（`open(index=True)`）は保存データのコピーを保持するようになり、
  取得したオブジェクトを保存せずに変更してもキャッシュが汚れなくなりました。
- 同じ ID のオブジェクト同士が `==` で等しくなり、`set` / `dict` のキーとして使えるようになりました。
- `save()` が `self` を返すようになりました（`User(name="a").save().id` のように書けます）。
- 存在しないフィールド名をコンストラクタ・`where()`・`order_by` に渡した場合はエラーになります（従来は黙って無視）。
- `__repr__` ではリレーションを `user_id=...` のように ID で表示します（表示のためにDBを読みません）。

### 修正
- `time` モジュールが `datetime.time` に上書きされ、shelve のオープン再試行時に
  `AttributeError` で失敗する不具合を修正。
- Windows でロック待ちが約 10 秒を超えると `OSError` になる不具合を修正（タイムアウト付きの待機に変更）。
- `CharField(max_length=...)` が値 `None` のときに `TypeError` になる不具合を修正。
- `FloatField` が整数（例: `price=100`）を受け付けない不具合を修正。`IntegerField` / `FloatField` が `bool` を受け付ける不具合を修正。
- 日付・時刻フィールドに ISO 形式の文字列を渡すと、文字列のまま保持されていた不具合を修正（型変換して保持）。
- `DateField` に `datetime` を渡すと保存後に読み込めなくなる不具合を修正（日付部分のみ保存）。
- インスタンス生成後に代入した値が `save()` 時に検証されなかった不具合を修正。
- `clear_database()` 後もインデックスキャッシュに古いデータが残る不具合を修正。
- `order_by` の対象に `None` が含まれると `TypeError` になる不具合を修正（`None` は末尾に並びます）。
- 参照先が削除済みの `ManyToManyField` / `ForeignKey` を含むデータが読み込めなくなる不具合を修正。
- ユニーク制約が `ForeignKey` で正しく判定されない不具合を修正。
- 後から追加したフィールドを持たない古いデータを読み込むと必須エラーになる不具合を修正（デフォルト値を使用）。
- 孫クラス（継承したモデル）が削除時のカスケード処理の対象にならない不具合を修正。
- `base_dir` のディレクトリが存在しない場合にエラーになる不具合を修正（自動作成）。
- `default=[]` などのミュータブルなデフォルト値がインスタンス間で共有される不具合を修正。
- ドキュメントのクイックスタートのコードがそのままでは動作しなかった問題を修正。

### セキュリティ
- `shelve` は内部で `pickle` を使用するため、信頼できないデータベースファイルを開くと任意コードが実行され得ることを
  README / ドキュメントに明記しました。データの受け渡しには JSON を使用してください。
- `import_json()` で入力データの構造（リストであること、各要素が `id` を持つ辞書であること）を検証し、
  全件の検証が通るまで保存しないようにしました。
- 削除済みの Web UI（`webui.py`）向けの検証スクリプトを削除しました。

## [1.1.1] - 2026-01-27

### 追加
- LICENSE（BSD 3-Clause）を追加。

### 変更
- README とドキュメントページを更新。

## [1.1.0] - 2026-01-27

### 追加
- マルチプロセス / CGI 対応: ファイルロック機構（`msvcrt` / `fcntl`）を導入。
- GitHub Pages 用のドキュメントページ。

### 変更
- `AutoField` がプロセスを跨いで安全に採番されるよう修正。
- 日付型や数値型のバリデーションを強化。
- Web UI（`webui.py`）を削除。

## [1.0.0] - 2025-05-22

### 追加
- 初版リリース。モデル定義、バリデーション、`ForeignKey` / `ManyToManyField`、`AutoField`、JSON 入出力などの基本機能。

[1.2.0]: https://github.com/monou-jp/Shelflet/compare/fb87bd1...v1.2.0
[1.1.1]: https://github.com/monou-jp/Shelflet/compare/4257d61...fb87bd1
[1.1.0]: https://github.com/monou-jp/Shelflet/compare/01cf17b...4257d61
[1.0.0]: https://github.com/monou-jp/Shelflet/commit/01cf17b
