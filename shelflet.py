"""
Shelflet - Python 標準ライブラリ ``shelve`` をベースにした超軽量 ORM

外部ライブラリ・データベースサーバー不要で、モデル定義・バリデーション・
リレーション・自動採番・JSON 入出力・マルチプロセス排他制御を提供します。

.. warning::
    ``shelve`` は内部で ``pickle`` を使用します。信頼できない第三者から受け取った
    データベースファイルを開かないでください（任意コード実行の危険があります）。
    データの受け渡しには ``export_json`` / ``import_json`` を使用してください。
"""
import copy
import json
import operator
import os
import re
import shelve
import threading
import time as _time
import uuid
import warnings
from contextlib import contextmanager
from datetime import date, datetime, time

__version__ = "1.2.0"

__all__ = [
    # モデル
    "Model", "Query",
    # フィールド
    "Field", "AutoField", "IntegerField", "FloatField", "CharField", "TextField",
    "EmailField", "BooleanField", "DateTimeField", "DateField", "TimeField",
    "JSONField", "ForeignKey", "ManyToManyField",
    # 例外
    "ShelfletError", "FieldError", "ProtectedError", "DoesNotExist",
    "MultipleObjectsReturned", "LockTimeoutError",
    # 設定
    "LOCK_TIMEOUT",
]

#: ファイルロック取得のタイムアウト秒数（None で無制限に待機）
LOCK_TIMEOUT = 30.0

#: dbm 実装ごとに生成されうるファイルの接尾辞
_DB_FILE_SUFFIXES = ("", ".bak", ".dat", ".dir", ".db", ".pag", "-journal", "-wal", "-shm")

_LEGACY_DEFAULT_DB_FILE = "data.db"


# --------------------
# 例外
# --------------------
class ShelfletError(Exception):
    """Shelflet が送出する例外の基底クラス"""


class FieldError(ShelfletError, ValueError):
    """存在しないフィールドや不正な検索条件が指定された"""


class ProtectedError(ShelfletError):
    """on_delete="protect" により削除できない"""


class DoesNotExist(ShelfletError, LookupError):
    """対象のオブジェクトが存在しない"""


class MultipleObjectsReturned(ShelfletError):
    """get() で複数のオブジェクトが見つかった"""


class LockTimeoutError(ShelfletError, TimeoutError):
    """ファイルロックを時間内に取得できなかった"""


# --------------------
# ファイルロック（OS別）
# --------------------
if os.name == "nt":
    import msvcrt

    def _try_lock(f):
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import errno
    import fcntl

    def _try_lock(f):
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as e:
            if e.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                return False
            raise

    def _unlock(f):
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def lock_file(f, timeout=None):
    """
    ファイルに排他ロックをかける（取得できるまで待機）

    Args:
        f: open() 済みのファイルオブジェクト
        timeout (float, optional): 待機する最大秒数。None の場合は無制限

    Raises:
        LockTimeoutError: timeout 秒以内にロックを取得できなかった場合
    """
    deadline = None if timeout is None else _time.monotonic() + timeout
    delay = 0.002
    while not _try_lock(f):
        if deadline is not None and _time.monotonic() >= deadline:
            raise LockTimeoutError(f"ロックを {timeout} 秒以内に取得できませんでした: {getattr(f, 'name', f)}")
        _time.sleep(delay)
        delay = min(delay * 2, 0.05)


def unlock_file(f):
    """lock_file() で取得したロックを解放する"""
    try:
        _unlock(f)
    except OSError:
        pass


# プロセス内の全 DB 操作を直列化するロック（再入可能）
_db_lock = threading.RLock()
# 現在このプロセスが保持しているファイルロック {絶対パス: [file, depth]}（_db_lock で保護）
_held_locks = {}


class _FileLock:
    """
    プロセス間排他ロック（同一プロセス内では再入可能）

    ロック中は _db_lock も保持するため、スレッド間でも排他されます。
    """

    def __init__(self, path, timeout=None):
        self.path = os.path.abspath(path)
        self.timeout = timeout

    def __enter__(self):
        _db_lock.acquire()
        try:
            entry = _held_locks.get(self.path)
            if entry is not None:
                entry[1] += 1
                return self
            directory = os.path.dirname(self.path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            f = open(self.path, "a+")
            try:
                lock_file(f, LOCK_TIMEOUT if self.timeout is None else self.timeout)
            except BaseException:
                f.close()
                raise
            _held_locks[self.path] = [f, 1]
            return self
        except BaseException:
            _db_lock.release()
            raise

    def __exit__(self, *exc):
        try:
            entry = _held_locks[self.path]
            entry[1] -= 1
            if entry[1] == 0:
                del _held_locks[self.path]
                try:
                    unlock_file(entry[0])
                finally:
                    entry[0].close()
        finally:
            _db_lock.release()
        return False


def _shelve_open_with_retry(filename, flag="c", retries=20, wait=0.1):
    last_error = None
    for _ in range(retries):
        try:
            return shelve.open(filename, flag=flag, writeback=False)
        except Exception as e:  # ウイルス対策ソフト等による一時的なファイル占有に備える
            last_error = e
            _time.sleep(wait)
    raise last_error


@contextmanager
def _safe_shelve_open(filename, flag="c", writeback=False):
    """
    マルチプロセス対応の安全な shelve.open（コンテキストマネージャ）

    ``<filename>.lock`` によるファイルロックを取得してから shelve を開き、
    ブロックを抜けると必ず閉じてロックを解放します。
    """
    with _FileLock(filename + ".lock"):
        db = _shelve_open_with_retry(filename, flag=flag)
        try:
            yield db
        finally:
            db.close()


def _db_exists(path):
    return any(os.path.exists(path + ext) for ext in ("", ".dat", ".db", ".dir"))


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


# --------------------
# フィールド定義
# --------------------
class Field:
    """
    フィールドの基底クラス
    全てのフィールドタイプはこのクラスを継承する

    独自フィールドを作る場合は ``to_python()``（型変換・型チェック）と
    ``validate()``（値の検証）をオーバーライドしてください。
    """

    def __init__(self, required=False, default=None, unique=False, choices=None, validators=None,
                 help_text=None):
        """
        Args:
            required (bool): 必須フィールドかどうか
            default: デフォルト値。呼び出し可能オブジェクトを渡すとインスタンス生成ごとに呼ばれる
            unique (bool): ユニーク制約があるかどうか
            choices (iterable, optional): 許可する値の一覧。``(値, ラベル)`` のタプルも可
            validators (list, optional): 値を受け取る関数のリスト。ValueError を送出するか False を返すとエラー
            help_text (str, optional): 説明文（ドキュメント用途）
        """
        self.required = required
        self.default = default
        self.unique = unique
        self.choices = list(choices) if choices is not None else None
        self.validators = list(validators or [])
        self.help_text = help_text
        self.name = None   # ModelMeta によって設定される
        self.model = None  # ModelMeta によって設定される

    # --- 値の生成・変換 ---
    def get_default(self):
        """デフォルト値を返す（ミュータブルな値はコピーして返す）"""
        default = self.default
        if callable(default):
            return default()
        if isinstance(default, (list, dict, set)):
            return copy.deepcopy(default)
        return default

    def to_python(self, value):
        """入力値を Python の値に変換する。型が不正な場合は TypeError"""
        return value

    def validate(self, value):
        """
        値のバリデーションを行う

        Raises:
            ValueError: 必須フィールドに値がない場合
        """
        if self.required and value is None:
            raise ValueError(f"{self.name} は必須です")

    def clean(self, value):
        """to_python → validate → choices/validators を実行し、変換後の値を返す"""
        value = self.to_python(value)
        self.validate(value)
        if value is not None:
            if self.choices is not None:
                allowed = [c[0] if isinstance(c, (tuple, list)) else c for c in self.choices]
                if value not in allowed:
                    raise ValueError(f"{self.name} は {allowed} のいずれかである必要があります")
            for validator in self.validators:
                if validator(value) is False:
                    raise ValueError(f"{self.name} の値 {value!r} は不正です")
        return value

    # --- 永続化 ---
    def to_db(self, value):
        """保存用（JSON 互換）の値に変換する"""
        return value

    def from_db(self, value):
        """保存された値を Python の値に戻す"""
        return value

    def dump(self, obj):
        return self.to_db(obj.__dict__.get(self.name))

    def load(self, obj, raw):
        obj.__dict__[self.name] = self.from_db(raw)

    def load_missing(self, obj):
        """保存データにこのフィールドが無い場合（後から追加したフィールド等）"""
        obj.__dict__[self.name] = self.get_default()

    def pre_save(self, obj):
        """保存直前に呼ばれるフック"""

    def __repr__(self):
        return f"<{self.__class__.__name__}: {self.name}>"


class AutoField(Field):
    """
    自動採番フィールド（1, 2, 3, ...）

    採番はモデル・フィールドごとに独立し、``<db_file>.counter`` に保存されます。
    ファイルロックにより、マルチスレッド・マルチプロセスでも重複しません。
    """

    def __init__(self, **kwargs):
        kwargs.setdefault("required", True)
        kwargs.setdefault("unique", False)
        super().__init__(**kwargs)

    def _counter_path(self):
        return self.model.get_db_path() + ".counter"

    @staticmethod
    def _read_counter(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.loads(f.read() or "{}")
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _write_counter(path, data):
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)

    def next_value(self):
        """次の番号を払い出す"""
        path = self._counter_path()
        with _FileLock(path + ".lock"):
            data = self._read_counter(path)
            current = data.get(self.name)
            if not isinstance(current, int):
                # 初回はデータベース上の最大値から開始する
                current = self.model._max_int_value(self.name)
            current += 1
            data[self.name] = current
            self._write_counter(path, data)
            return current

    def bump(self, value):
        """明示的に指定された値がカウンターを超えていればカウンターを進める"""
        if not isinstance(value, int) or isinstance(value, bool):
            return
        path = self._counter_path()
        if not os.path.exists(path):
            return  # 次回採番時にDBの最大値から初期化される
        with _FileLock(path + ".lock"):
            data = self._read_counter(path)
            current = data.get(self.name)
            if isinstance(current, int) and value > current:
                data[self.name] = value
                self._write_counter(path, data)

    def get_default(self):
        return None

    def load_missing(self, obj):
        obj.__dict__[self.name] = None

    def to_python(self, value):
        if value is None:
            return self.next_value()
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{self.name} は自動採番された整数である必要があります")
        return value


class _NumberField(Field):
    def __init__(self, min_value=None, max_value=None, **kwargs):
        super().__init__(**kwargs)
        self.min_value = min_value
        self.max_value = max_value

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        if self.min_value is not None and value < self.min_value:
            raise ValueError(f"{self.name} は {self.min_value} 以上である必要があります")
        if self.max_value is not None and value > self.max_value:
            raise ValueError(f"{self.name} は {self.max_value} 以下である必要があります")


class IntegerField(_NumberField):
    """整数フィールド（min_value / max_value 指定可）"""

    def to_python(self, value):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            raise TypeError(f"{self.name} は数値である必要があります")
        return value


class FloatField(_NumberField):
    """浮動小数点数フィールド（int も受け付け float に変換。min_value / max_value 指定可）"""

    def to_python(self, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{self.name} は浮動小数点数である必要があります")
        return float(value)


class CharField(Field):
    """短い文字列フィールド（max_length / min_length 指定可）"""

    def __init__(self, max_length=None, min_length=None, **kwargs):
        super().__init__(**kwargs)
        self.max_length = max_length
        self.min_length = min_length

    def to_python(self, value):
        if value is not None and not isinstance(value, str):
            raise TypeError(f"{self.name} は文字列である必要があります")
        return value

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        if self.max_length is not None and len(value) > self.max_length:
            raise ValueError(f"{self.name} は最大 {self.max_length} 文字です")
        if self.min_length is not None and len(value) < self.min_length:
            raise ValueError(f"{self.name} は最低 {self.min_length} 文字必要です")


class TextField(CharField):
    """長い文字列フィールド"""


class EmailField(CharField):
    """メールアドレスフィールド（簡易形式チェック付き）"""

    _pattern = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

    def __init__(self, max_length=254, **kwargs):
        super().__init__(max_length=max_length, **kwargs)

    def validate(self, value):
        super().validate(value)
        if value is not None and not self._pattern.match(value):
            raise ValueError(f"{self.name} はメールアドレスの形式である必要があります")


class BooleanField(Field):
    """真偽値フィールド"""

    def to_python(self, value):
        if value is not None and not isinstance(value, bool):
            raise TypeError(f"{self.name} は True/False である必要があります")
        return value


class _TemporalField(Field):
    _type = None
    _type_label = ""

    def __init__(self, min_value=None, max_value=None, **kwargs):
        super().__init__(**kwargs)
        self.min_value = min_value
        self.max_value = max_value

    def _parse(self, value):
        raise NotImplementedError

    def to_python(self, value):
        if value is None:
            return None
        try:
            return self._parse(value)
        except (ValueError, TypeError):
            raise TypeError(f"{self.name} は {self._type_label} 型または ISO 形式の文字列である必要があります")

    def validate(self, value):
        super().validate(value)
        if value is None:
            return
        if self.min_value is not None and value < self.to_python(self.min_value):
            raise ValueError(f"{self.name} は {self.min_value} 以降である必要があります")
        if self.max_value is not None and value > self.to_python(self.max_value):
            raise ValueError(f"{self.name} は {self.max_value} 以前である必要があります")

    def to_db(self, value):
        return value.isoformat() if hasattr(value, "isoformat") else value

    def from_db(self, value):
        if value is None:
            return None
        try:
            return self._parse(value)
        except (ValueError, TypeError):
            return value


class DateTimeField(_TemporalField):
    """
    日時フィールド

    Args:
        auto_now (bool): 保存のたびに現在日時を設定する
        auto_now_add (bool): 作成時に現在日時を設定する
    """
    _type_label = "datetime"

    def __init__(self, min_value=None, max_value=None, auto_now=False, auto_now_add=False, **kwargs):
        super().__init__(min_value=min_value, max_value=max_value, **kwargs)
        self.auto_now = auto_now
        self.auto_now_add = auto_now_add

    def _parse(self, value):
        if isinstance(value, datetime):
            return value
        if isinstance(value, date):
            return datetime(value.year, value.month, value.day)
        if isinstance(value, str):
            return datetime.fromisoformat(value)
        raise TypeError

    def get_default(self):
        if self.default is None and (self.auto_now or self.auto_now_add):
            return datetime.now()
        return super().get_default()

    def pre_save(self, obj):
        if self.auto_now:
            obj.__dict__[self.name] = datetime.now()


class DateField(_TemporalField):
    """日付フィールド（datetime を渡した場合は日付部分のみ保存）"""
    _type_label = "date"

    def _parse(self, value):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        if isinstance(value, str):
            try:
                return date.fromisoformat(value)
            except ValueError:
                return datetime.fromisoformat(value).date()
        raise TypeError


class TimeField(_TemporalField):
    """時刻フィールド"""
    _type_label = "time"

    def _parse(self, value):
        if isinstance(value, time):
            return value
        if isinstance(value, datetime):
            return value.time()
        if isinstance(value, str):
            return time.fromisoformat(value)
        raise TypeError


class JSONField(Field):
    """
    JSON 互換の値（dict / list / str / 数値 / bool / None）を保存するフィールド

    ミュータブルなデフォルト値は ``default=dict`` や ``default=list`` のように指定してください。
    """

    def to_python(self, value):
        if value is None:
            return None
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            raise TypeError(f"{self.name} は JSON に変換可能な値である必要があります")
        return value

    def to_db(self, value):
        return copy.deepcopy(value)

    def from_db(self, value):
        return copy.deepcopy(value)


def _key(value):
    """比較用のキー（モデルなら ID、それ以外は文字列化）"""
    if value is None:
        return None
    if isinstance(value, Model):
        value = value.id
    return str(value)


class _RelationField(Field):
    """ForeignKey / ManyToManyField 共通処理（遅延ロード用のデスクリプタ）"""

    def __init__(self, model_class, backref=None, **kwargs):
        super().__init__(**kwargs)
        self._to = model_class
        self.backref = backref

    @property
    def model_class(self):
        """参照先のモデルクラス（文字列指定の場合はここで解決する）"""
        to = self._to
        if isinstance(to, str):
            if to == "self":
                return self.model
            resolved = _registry.get(to)
            if resolved is None:
                raise FieldError(f"モデル '{to}' が見つかりません")
            return resolved
        return to

    def _safe_model_class(self):
        try:
            return self.model_class
        except FieldError:
            return None

    def _target_name(self):
        to = self._to
        if isinstance(to, str):
            return self.model.__name__ if to == "self" else to
        return to.__name__

    @property
    def _raw_key(self):
        return "_raw_" + self.name

    def __set__(self, obj, value):
        obj.__dict__.pop(self._raw_key, None)
        obj.__dict__[self.name] = value


class ForeignKey(_RelationField):
    """
    外部キー（多対1）フィールド
    他のモデルへの参照を保持する。参照先はアクセス時に遅延ロードされる
    """

    ON_DELETE_CHOICES = (None, "cascade", "set_null", "protect", "do_nothing")

    def __init__(self, model_class, backref=None, required=False, null=False, on_delete=None, **kwargs):
        """
        Args:
            model_class: 参照先のモデルクラス、またはクラス名の文字列（自己参照は "self"）
            backref (str, optional): 逆参照メソッドの名前
            required (bool): 必須かどうか
            null (bool): required=True でも None を許容するかどうか
            on_delete (str, optional): 参照先削除時の動作
                - None / "do_nothing": 何もしない（参照は None として読み込まれる）
                - "cascade": 参照元も削除する
                - "set_null": 参照を None にする
                - "protect": 参照元が存在する間は削除させない（ProtectedError）
        """
        super().__init__(model_class, backref=backref, required=required, **kwargs)
        if on_delete not in self.ON_DELETE_CHOICES:
            raise ValueError(f"on_delete は {self.ON_DELETE_CHOICES} のいずれかを指定してください")
        if on_delete == "set_null" and required and not null:
            raise ValueError("on_delete='set_null' は required=True かつ null=False と併用できません")
        self.null = null
        self.on_delete = on_delete

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        d = obj.__dict__
        if self.name in d:
            return d[self.name]
        raw = d.get(self._raw_key)
        value = self.model_class.get_by_id(raw) if raw is not None else None
        d[self.name] = value
        return value

    def raw_id(self, obj):
        """参照先を読み込まずに ID を返す"""
        d = obj.__dict__
        if self.name in d:
            value = d[self.name]
            return value.id if isinstance(value, Model) else value
        return d.get(self._raw_key)

    def is_loaded(self, obj):
        return self.name in obj.__dict__

    def to_python(self, value):
        if value is not None and not isinstance(value, self.model_class):
            raise TypeError(f"{self.name} は {self.model_class.__name__} のインスタンスである必要があります")
        return value

    def validate(self, value):
        if not self.null:
            super().validate(value)

    def dump(self, obj):
        return self.raw_id(obj)

    def load(self, obj, raw):
        obj.__dict__[self._raw_key] = raw

    def load_missing(self, obj):
        obj.__dict__[self._raw_key] = None


class ManyToManyField(_RelationField):
    """
    多対多フィールド
    他のモデルへの複数の参照をリストで保持する。参照先はアクセス時に遅延ロードされる
    """

    def __init__(self, model_class, backref=None, **kwargs):
        """
        Args:
            model_class: 参照先のモデルクラス、またはクラス名の文字列（自己参照は "self"）
            backref (str, optional): 逆参照メソッドの名前
        """
        kwargs["required"] = False  # 多対多は常に required=False
        super().__init__(model_class, backref=backref, **kwargs)

    def get_default(self):
        return []

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        d = obj.__dict__
        if self.name in d:
            return d[self.name]
        target = self.model_class
        items = [target.get_by_id(i) for i in d.get(self._raw_key) or []]
        value = [o for o in items if o is not None]  # 削除済みの参照は除外
        d[self.name] = value
        return value

    def raw_ids(self, obj):
        d = obj.__dict__
        if self.name in d:
            return [o.id if isinstance(o, Model) else o for o in d[self.name] or []]
        return list(d.get(self._raw_key) or [])

    def is_loaded(self, obj):
        return self.name in obj.__dict__

    def to_python(self, value):
        if value is None:
            return []
        if isinstance(value, tuple):
            value = list(value)
        if not isinstance(value, list):
            raise TypeError(f"{self.name} はリストである必要があります")
        for item in value:
            if not isinstance(item, self.model_class):
                raise TypeError(f"{self.name} の要素は {self.model_class.__name__} である必要があります")
        return value

    def dump(self, obj):
        return self.raw_ids(obj)

    def load(self, obj, raw):
        obj.__dict__[self._raw_key] = list(raw or [])

    def load_missing(self, obj):
        obj.__dict__[self._raw_key] = []


# --------------------
# 検索（ルックアップ）
# --------------------
def _null_safe(fn):
    def wrapper(a, b):
        if a is None:
            return False
        try:
            return bool(fn(a, b))
        except TypeError:
            return False
    return wrapper


_LOOKUPS = {
    "exact": lambda a, b: a == b,
    "ne": lambda a, b: a != b,
    "gt": _null_safe(operator.gt),
    "gte": _null_safe(operator.ge),
    "lt": _null_safe(operator.lt),
    "lte": _null_safe(operator.le),
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
    "contains": _null_safe(lambda a, b: b in a),
    "icontains": _null_safe(lambda a, b: str(b).lower() in str(a).lower()),
    "startswith": _null_safe(lambda a, b: str(a).startswith(b)),
    "endswith": _null_safe(lambda a, b: str(a).endswith(b)),
    "isnull": lambda a, b: (a is None) == bool(b),
    "regex": _null_safe(lambda a, b: re.search(b, str(a)) is not None),
}

_M2M_LOOKUPS = {
    "exact": lambda ids, b: set(ids) == set(b) if isinstance(b, list) else b in ids,
    "contains": lambda ids, b: b in ids,
    "in": lambda ids, b: any(i in b for i in ids),
    "isnull": lambda ids, b: (len(ids) == 0) == bool(b),
}


# --------------------
# モデル定義
# --------------------
_registry = {}        # クラス名 -> 具象モデル（文字列参照の解決用）
_models = []          # 定義された具象モデルの一覧
_pending_backrefs = []  # 参照先が未定義の (model, field)
_deleting = threading.local()


def _attach_backref(model, field):
    def related(self):
        """逆参照によって関連オブジェクトを取得する"""
        if isinstance(field, ManyToManyField):
            return model.where(**{field.name + "__contains": self})
        return model.where(**{field.name: self})
    related.__name__ = field.backref
    related.__doc__ = f"{model.__name__}.{field.name} の逆参照"
    setattr(field.model_class, field.backref, related)


class ModelMeta(type):
    """
    モデルクラスのメタクラス
    クラス定義時にフィールドを収集（継承を含む）し、逆参照メソッドを設定する
    """

    def __new__(mcs, name, bases, attrs):
        is_base = not any(isinstance(b, ModelMeta) for b in bases)
        abstract = bool(attrs.pop("__abstract__", False)) or is_base

        # 親クラスのフィールドを継承（インスタンスはコピーする）
        fields = {}
        for base in reversed(bases):
            for fname, field in getattr(base, "_fields", {}).items():
                fields[fname] = copy.copy(field)
        for key, val in list(attrs.items()):
            if isinstance(val, Field):
                fields.pop(key, None)
                fields[key] = val
            elif key in fields:
                del fields[key]  # 非フィールドで上書きされた場合は削除
        attrs["_fields"] = fields

        if not is_base:
            # db_file 未指定時はクラス名から決める（全モデルが同じファイルを共有しないように）
            attrs["_implicit_db_file"] = "db_file" not in attrs
            if "db_file" not in attrs:
                attrs["db_file"] = f"{name.lower()}.db"
            attrs.setdefault("_index_cache", None)

        cls = super().__new__(mcs, name, bases, attrs)
        cls._abstract = abstract
        for fname, field in fields.items():
            field.name = fname
            field.model = cls
            setattr(cls, fname, field)

        if abstract:
            return cls

        _registry[name] = cls
        _models.append(cls)

        # 逆参照（backref）の設定
        for field in fields.values():
            if isinstance(field, _RelationField) and field.backref:
                try:
                    field.model_class
                except FieldError:
                    _pending_backrefs.append((cls, field))
                else:
                    _attach_backref(cls, field)
        for pending in list(_pending_backrefs):
            if pending[1]._target_name() == name:
                _pending_backrefs.remove(pending)
                _attach_backref(*pending)
        return cls


class Model(metaclass=ModelMeta):
    """
    モデルの基底クラス
    全てのモデルはこのクラスを継承する

    クラス属性:
        db_file (str): 保存先ファイル名。省略時は ``<クラス名小文字>.db``
        base_dir (str): データベースファイルを置くディレクトリ
        __abstract__ (bool): True にすると保存先を持たない抽象モデルになる（フィールド継承用）
    """
    db_file = _LEGACY_DEFAULT_DB_FILE
    _index_cache = None  # インデックスキャッシュ {id(str): 保存データ(dict)}
    __version__ = __version__
    base_dir = None      # データベースファイルのベースディレクトリ

    def __init__(self, **kwargs):
        """
        モデルのインスタンスを初期化する

        Args:
            **kwargs: フィールド名と値のペア（id を指定することも可能）

        Raises:
            TypeError: 型が不正、または存在しないフィールドが指定された場合
            ValueError: 値の検証に失敗した場合
        """
        cls = type(self)
        if cls._abstract:
            raise TypeError(f"{cls.__name__} は抽象モデルのためインスタンス化できません")
        unknown = set(kwargs) - set(cls._fields) - {"id"}
        if unknown:
            raise TypeError(f"{cls.__name__} に存在しないフィールドです: {', '.join(sorted(unknown))}")
        if "id" not in cls._fields:
            given = kwargs.get("id")
            self.id = given if given is not None else str(uuid.uuid4())
        for name, field in cls._fields.items():
            value = kwargs[name] if name in kwargs else field.get_default()
            setattr(self, name, field.clean(value))

    # ---------- 基本 ----------
    @classmethod
    def get_db_path(cls):
        """データベースファイルのフルパスを取得する"""
        path = cls.db_file
        if cls.base_dir and not os.path.isabs(path):
            path = os.path.join(cls.base_dir, path)
        if cls.__dict__.get("_implicit_db_file") and not cls.__dict__.get("_legacy_checked"):
            cls._legacy_checked = True
            legacy = os.path.join(os.path.dirname(path), _LEGACY_DEFAULT_DB_FILE)
            if not _db_exists(path) and _db_exists(legacy):
                warnings.warn(
                    f"{cls.__name__}: v1.2.0 から db_file 未指定時の保存先は '{cls.db_file}' に変わりました。"
                    f"既存の '{_LEGACY_DEFAULT_DB_FILE}' を使い続ける場合は "
                    f"db_file = '{_LEGACY_DEFAULT_DB_FILE}' を明示してください。",
                    stacklevel=2,
                )
        return path

    def __eq__(self, other):
        if not isinstance(other, Model):
            return NotImplemented
        return type(self) is type(other) and self.id is not None and str(self.id) == str(other.id)

    def __hash__(self):
        return hash((type(self).__name__, str(self.id)))

    def __repr__(self):
        parts = []
        for k, field in self._fields.items():
            if isinstance(field, ForeignKey):
                parts.append(f"{k}_id={field.raw_id(self)!r}")
            elif isinstance(field, ManyToManyField):
                parts.append(f"{k}_ids={field.raw_ids(self)!r}")
            else:
                parts.append(f"{k}={self.__dict__.get(k)!r}")
        return f"<{self.__class__.__name__} id={self.id}, {', '.join(parts)}>"

    # ---------- シリアライズ ----------
    def to_dict(self):
        """オブジェクトを辞書形式（JSON 互換）に変換する。リレーションは ID で表す"""
        data = {name: field.dump(self) for name, field in self._fields.items()}
        data["id"] = self.id
        return data

    @classmethod
    def from_dict(cls, data):
        """to_dict() 形式の辞書からオブジェクトを生成する（検証は save() 時に行われる）"""
        if not isinstance(data, dict) or data.get("id") is None:
            raise ValueError("データは 'id' を含む辞書である必要があります")
        obj = cls.__new__(cls)
        for name, field in cls._fields.items():
            if name in data:
                field.load(obj, data[name])
            else:
                field.load_missing(obj)
        if "id" not in cls._fields:
            obj.__dict__["id"] = data["id"]
        return obj

    _from_dict = from_dict  # 後方互換

    # ---------- 検証・保存・削除 ----------
    def clean(self):
        """モデル全体の検証フック。複数フィールドにまたがるチェックはここで ValueError を送出する"""

    def full_clean(self):
        """全フィールドと clean() を検証する"""
        for name, field in self._fields.items():
            if isinstance(field, _RelationField) and not field.is_loaded(self):
                continue  # 未ロードの参照（保存済みの値）は再検証しない
            value = getattr(self, name) if isinstance(field, _RelationField) else self.__dict__.get(name)
            setattr(self, name, field.clean(value))
        self.clean()

    def save(self):
        """
        オブジェクトをデータベースに保存する（新規作成・更新どちらも）
        保存前に全フィールドの検証とユニーク制約のチェックを行う

        Returns:
            self
        """
        type(self)._save_objects([self])
        return self

    @classmethod
    def _save_objects(cls, objs):
        objs = list(objs)
        if not objs:
            return
        for obj in objs:
            if type(obj) is not cls:
                raise TypeError(f"{cls.__name__} 以外のオブジェクトは保存できません: {obj!r}")
            for field in cls._fields.values():
                field.pre_save(obj)
            obj.full_clean()
        rows = [obj.to_dict() for obj in objs]

        unique_fields = [name for name, f in cls._fields.items() if f.unique]
        with _safe_shelve_open(cls.get_db_path()) as db:
            if unique_fields:
                saving_ids = set()
                seen = {name: {} for name in unique_fields}
                for row in rows:
                    rid = str(row["id"])
                    saving_ids.add(rid)
                    for name in unique_fields:
                        value = row.get(name)
                        if value is None:
                            continue
                        k = json.dumps(value, sort_keys=True, default=str)
                        if seen[name].get(k, rid) != rid:
                            raise ValueError(f"{name}の値 '{value}' が重複しています。ユニークな値を指定してください。")
                        seen[name][k] = rid
                for key in db.keys():
                    if str(key) in saving_ids:
                        continue
                    stored = db[key]
                    for name in unique_fields:
                        value = stored.get(name)
                        if value is not None and json.dumps(value, sort_keys=True, default=str) in seen[name]:
                            raise ValueError(f"{name}の値 '{value}' は既に使用されています。ユニークな値を指定してください。")
            for row in rows:
                db[str(row["id"])] = row

        if cls._index_cache is not None:
            for row in rows:
                cls._index_cache[str(row["id"])] = copy.deepcopy(row)

        for name, field in cls._fields.items():
            if isinstance(field, AutoField):
                values = [row.get(name) for row in rows if isinstance(row.get(name), int)]
                if values:
                    field.bump(max(values))

    def delete(self):
        """
        オブジェクトをデータベースから削除する
        ForeignKey の on_delete 設定に従って関連オブジェクトも処理し、
        ManyToManyField からの参照は自動的に取り除く

        Raises:
            ProtectedError: on_delete="protect" の参照元が存在する場合
        """
        cls = type(self)
        marker = (cls.__name__, str(self.id))
        in_progress = getattr(_deleting, "items", None)
        if in_progress is None:
            in_progress = _deleting.items = set()
        if marker in in_progress:
            return  # 循環参照による無限再帰を防ぐ
        with _db_lock:
            in_progress.add(marker)
            try:
                relations = [
                    (model, name, field)
                    for model in _models
                    for name, field in model._fields.items()
                    if isinstance(field, _RelationField) and field._safe_model_class() is cls
                ]
                # 先に protect をチェック（途中まで削除されるのを防ぐ）
                for model, name, field in relations:
                    if isinstance(field, ForeignKey) and field.on_delete == "protect":
                        if model.exists(**{name: self}):
                            raise ProtectedError(
                                f"{model.__name__}.{name} から参照されているため {cls.__name__} を削除できません")
                for model, name, field in relations:
                    if isinstance(field, ForeignKey):
                        if field.on_delete == "cascade":
                            for obj in model.where(**{name: self}):
                                obj.delete()
                        elif field.on_delete == "set_null":
                            objs = model.where(**{name: self})
                            for obj in objs:
                                setattr(obj, name, None)
                            model._save_objects(objs)
                    else:
                        objs = model.where(**{name + "__contains": self})
                        for obj in objs:
                            setattr(obj, name, [o for o in getattr(obj, name) if _key(o) != _key(self)])
                        model._save_objects(objs)

                with _safe_shelve_open(cls.get_db_path()) as db:
                    key = str(self.id)
                    if key in db:
                        del db[key]
                if cls._index_cache is not None:
                    cls._index_cache.pop(str(self.id), None)
            finally:
                in_progress.discard(marker)

    def refresh(self):
        """データベースの最新の内容で自身を更新する

        Raises:
            DoesNotExist: データベースに存在しない場合
        """
        fresh = type(self).get_by_id(self.id)
        if fresh is None:
            raise DoesNotExist(f"{type(self).__name__}(id={self.id}) は存在しません")
        self.__dict__.clear()
        self.__dict__.update(fresh.__dict__)
        return self

    # ---------- データベース操作 ----------
    @classmethod
    def open(cls, index=False):
        """
        データベースを開き、必要に応じてインデックスをメモリにロードする

        Args:
            index (bool): True の場合、全データをメモリにキャッシュする（読み込みの高速化）。
                キャッシュ中は他プロセスによる変更は反映されないため、
                必要に応じて再度 open(index=True) を呼び出してください。
        """
        with _db_lock:
            if index:
                with _safe_shelve_open(cls.get_db_path()) as db:
                    cls._index_cache = {str(k): v for k, v in db.items()}
            else:
                cls._index_cache = None

    @classmethod
    @contextmanager
    def exclusive(cls):
        """
        このモデルのデータベースをブロックの間ロックし続ける（プロセス間でも排他）

        「読み込み → 変更 → 保存」を他プロセスに割り込まれずに行いたい場合に使います。
        ロールバック機能はありません。

        例::

            with Product.exclusive():
                p = Product.get(code="A-1")
                p.stock -= 1
                p.save()
        """
        with _FileLock(cls.get_db_path() + ".lock"):
            yield cls

    @classmethod
    def _raw_rows(cls):
        with _db_lock:
            if cls._index_cache is not None:
                return list(cls._index_cache.values())
            with _safe_shelve_open(cls.get_db_path()) as db:
                return list(db.values())

    @classmethod
    def _load_all(cls):
        return [cls.from_dict(row) for row in cls._raw_rows()]

    @classmethod
    def _max_int_value(cls, name):
        values = [row.get(name) for row in cls._raw_rows()]
        ints = [v for v in values if isinstance(v, int) and not isinstance(v, bool)]
        return max(ints) if ints else 0

    @classmethod
    def query(cls):
        """チェーン可能なクエリを返す（例: ``User.query().where(age__gte=20).order_by("-age")``）"""
        return Query(cls)

    @classmethod
    def all(cls, order_by=None, limit=None, offset=None):
        """
        モデルの全オブジェクトを取得する

        Args:
            order_by (str | list, optional): ソートするフィールド名。'-' で始まる場合は降順。
                複数指定する場合はリストで渡す
            limit (int, optional): 取得する最大件数
            offset (int, optional): スキップする件数（ページネーション用）
        """
        q = cls.query()
        if order_by:
            q = q.order_by(*([order_by] if isinstance(order_by, str) else order_by))
        if offset:
            q = q.offset(offset)
        if limit is not None:
            q = q.limit(limit)
        return q.all()

    @classmethod
    def where(cls, **conditions):
        """
        条件に一致するオブジェクトを検索する

        ``フィールド名__演算子=値`` の形式で比較演算子を指定できます。
        演算子: exact, ne, gt, gte, lt, lte, in, not_in, contains, icontains,
        startswith, endswith, isnull, regex

        例: ``User.where(age__gte=20, name__startswith="A")``
        """
        return cls.query().where(**conditions).all()

    @classmethod
    def exclude(cls, **conditions):
        """条件に一致しないオブジェクトを取得する"""
        return cls.query().exclude(**conditions).all()

    @classmethod
    def filter(cls, fn):
        """関数（各オブジェクトを受け取り真偽値を返す）でフィルタリングする"""
        return cls.query().filter(fn).all()

    @classmethod
    def get(cls, **conditions):
        """
        条件に一致するオブジェクトを 1 件取得する（無ければ None）

        Raises:
            MultipleObjectsReturned: 複数件一致した場合
        """
        if set(conditions) == {"id"}:
            return cls.get_by_id(conditions["id"])
        return cls.query().where(**conditions).get()

    @classmethod
    def first(cls, order_by=None, **conditions):
        """条件に一致する最初のオブジェクト（無ければ None）"""
        q = cls.query().where(**conditions)
        if order_by:
            q = q.order_by(*([order_by] if isinstance(order_by, str) else order_by))
        return q.first()

    @classmethod
    def count(cls, **conditions):
        """条件に一致する件数を返す"""
        if not conditions:
            return len(cls._raw_rows())
        return cls.query().where(**conditions).count()

    @classmethod
    def exists(cls, **conditions):
        """条件に一致するオブジェクトが存在するかどうか"""
        return cls.query().where(**conditions).exists()

    @classmethod
    def create(cls, **kwargs):
        """オブジェクトを作成して保存し、返す"""
        return cls(**kwargs).save()

    @classmethod
    def get_or_create(cls, defaults=None, **conditions):
        """
        条件に一致するオブジェクトを取得し、無ければ作成する（プロセス間で排他）

        Returns:
            tuple: (オブジェクト, 新規作成したかどうか)
        """
        with cls.exclusive():
            obj = cls.get(**conditions)
            if obj is not None:
                return obj, False
            params = {k: v for k, v in conditions.items() if "__" not in k}
            params.update(defaults or {})
            return cls.create(**params), True

    @classmethod
    def bulk_create(cls, objs):
        """
        複数のオブジェクトを 1 回のファイルオープンでまとめて保存する（save() の繰り返しより高速）

        Returns:
            list: 保存したオブジェクト
        """
        objs = list(objs)
        cls._save_objects(objs)
        return objs

    @classmethod
    def get_by_id(cls, obj_id):
        """
        ID によってオブジェクトを取得する

        Returns:
            Model: 見つかったオブジェクト、存在しない場合は None
        """
        if obj_id is None:
            return None
        key = str(obj_id)
        with _db_lock:
            if cls._index_cache is not None:
                raw = cls._index_cache.get(key)
            else:
                with _safe_shelve_open(cls.get_db_path()) as db:
                    raw = db.get(key)
        return cls.from_dict(raw) if raw else None

    @classmethod
    def export_json(cls, path, indent=2):
        """
        モデルの全データを JSON ファイルにエクスポートする

        Args:
            path (str): 出力先の JSON ファイルパス
            indent (int, optional): インデント幅
        """
        rows = [obj.to_dict() for obj in cls.all()]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=indent, default=str)

    @classmethod
    def import_json(cls, path, clear=False):
        """
        JSON ファイルからデータをインポートする（全件を検証してからまとめて保存）

        Args:
            path (str): インポート元の JSON ファイルパス
            clear (bool): True の場合、インポート前に既存データを削除する

        Returns:
            int: インポートした件数
        """
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("JSON のトップレベルはリストである必要があります")
        objs = [cls.from_dict(row) for row in data]
        if clear:
            cls.clear_database()
        cls._save_objects(objs)
        return len(objs)

    @classmethod
    def clear_database(cls):
        """データベースファイル（と自動採番カウンター）を物理的に削除する"""
        with _db_lock:
            db_path = cls.get_db_path()
            for ext in _DB_FILE_SUFFIXES + (".counter",):
                _remove_quietly(db_path + ext)
            for lock_path in (db_path + ".lock", db_path + ".counter.lock"):
                if os.path.abspath(lock_path) not in _held_locks:
                    _remove_quietly(lock_path)
            if cls._index_cache is not None:
                cls._index_cache = {}

    # ---------- クエリ用の内部処理 ----------
    @classmethod
    def _resolve_field(cls, name):
        if name == "id" and "id" not in cls._fields:
            return None
        field = cls._fields.get(name)
        if field is None:
            raise FieldError(f"{cls.__name__} にフィールド '{name}' はありません")
        return field

    @classmethod
    def _getter(cls, name):
        """比較・ソート用の値を取り出す関数"""
        field = cls._resolve_field(name)
        if field is None:
            return lambda obj: _key(obj.id)
        if isinstance(field, ForeignKey):
            return lambda obj: _key(field.raw_id(obj))
        if isinstance(field, ManyToManyField):
            return lambda obj: [_key(i) for i in field.raw_ids(obj)]
        return lambda obj: obj.__dict__.get(name)

    @classmethod
    def _compile_conditions(cls, conditions):
        tests = []
        for key, expected in conditions.items():
            name, op = key, "exact"
            if "__" in key:
                head, tail = key.rsplit("__", 1)
                if tail in _LOOKUPS:
                    name, op = head, tail
            field = cls._resolve_field(name)
            getter = cls._getter(name)

            if isinstance(field, ManyToManyField):
                if op not in _M2M_LOOKUPS:
                    raise FieldError(f"ManyToManyField '{name}' では '{op}' は使えません")
                fn = _M2M_LOOKUPS[op]
                if op == "isnull":
                    pass
                elif isinstance(expected, (list, tuple, set)):
                    expected = [_key(v) for v in expected]
                else:
                    expected = _key(expected)
            else:
                fn = _LOOKUPS[op]
                if op == "isnull":
                    pass
                elif field is None or isinstance(field, ForeignKey):
                    if op in ("in", "not_in"):
                        expected = [_key(v) for v in expected]
                    else:
                        expected = _key(expected)
                elif isinstance(field, _TemporalField) and op in ("exact", "ne", "gt", "gte", "lt", "lte", "in",
                                                                  "not_in"):
                    if op in ("in", "not_in"):
                        expected = [field.to_python(v) for v in expected]
                    elif expected is not None:
                        expected = field.to_python(expected)
            tests.append((getter, fn, expected))

        def match(obj):
            return all(fn(getter(obj), exp) for getter, fn, exp in tests)
        return match

    @classmethod
    def _sort(cls, objs, keys):
        for key in reversed(keys):
            desc = key.startswith("-")
            getter = cls._getter(key.lstrip("-"))

            def sort_key(obj, getter=getter):
                value = getter(obj)
                return (1, 0) if value is None else (0, value)
            objs.sort(key=sort_key, reverse=desc)
        return objs


class Query:
    """
    チェーン可能なクエリ。``Model.query()`` で取得する

    例::

        adults = (User.query()
                  .where(age__gte=20)
                  .exclude(status="banned")
                  .order_by("-age", "name")
                  .limit(10)
                  .all())
    """

    def __init__(self, model):
        self.model = model
        self._filters = []
        self._order = ()
        self._limit = None
        self._offset = 0

    def _clone(self):
        q = Query(self.model)
        q._filters = list(self._filters)
        q._order = self._order
        q._limit = self._limit
        q._offset = self._offset
        return q

    # --- 条件の追加 ---
    def where(self, **conditions):
        """条件（AND）を追加する"""
        q = self._clone()
        if conditions:
            q._filters.append(self.model._compile_conditions(conditions))
        return q

    def exclude(self, **conditions):
        """条件に一致するものを除外する"""
        q = self._clone()
        if conditions:
            m = self.model._compile_conditions(conditions)
            q._filters.append(lambda obj: not m(obj))
        return q

    def filter(self, fn):
        """関数による条件を追加する"""
        q = self._clone()
        q._filters.append(fn)
        return q

    def order_by(self, *keys):
        """ソート順を指定する（'-' で降順。複数指定可）"""
        for key in keys:
            self.model._resolve_field(key.lstrip("-"))
        q = self._clone()
        q._order = keys
        return q

    def limit(self, n):
        q = self._clone()
        q._limit = n
        return q

    def offset(self, n):
        q = self._clone()
        q._offset = n or 0
        return q

    # --- 評価 ---
    def _matched(self):
        return [obj for obj in self.model._load_all() if all(f(obj) for f in self._filters)]

    def all(self):
        """結果をリストで返す"""
        objs = self._matched()
        if self._order:
            self.model._sort(objs, self._order)
        start = self._offset or 0
        end = None if self._limit is None else start + self._limit
        return objs[start:end]

    def __iter__(self):
        return iter(self.all())

    def __len__(self):
        return len(self.all())

    def __getitem__(self, item):
        return self.all()[item]

    def __repr__(self):
        return f"<Query {self.model.__name__}: {self.all()!r}>"

    def count(self):
        return len(self.all())

    def exists(self):
        return bool(self.all())

    def first(self):
        results = self.limit(1).all()
        return results[0] if results else None

    def get(self):
        """1 件だけ返す（無ければ None、複数なら MultipleObjectsReturned）"""
        results = self.all()
        if len(results) > 1:
            raise MultipleObjectsReturned(f"{self.model.__name__} が {len(results)} 件見つかりました")
        return results[0] if results else None

    def values(self, *fields):
        """辞書（to_dict 形式）のリストで返す。フィールド名を指定するとその項目だけを返す"""
        for name in fields:
            self.model._resolve_field(name)
        rows = [obj.to_dict() for obj in self.all()]
        if fields:
            rows = [{k: row.get(k) for k in fields} for row in rows]
        return rows

    def delete(self):
        """一致したオブジェクトをすべて削除し、件数を返す"""
        objs = self.all()
        for obj in objs:
            obj.delete()
        return len(objs)

    def update(self, **values):
        """一致したオブジェクトのフィールドをまとめて更新・保存し、件数を返す"""
        for name in values:
            if name == "id" or name not in self.model._fields:
                raise FieldError(f"{self.model.__name__} のフィールド '{name}' は更新できません")
        objs = self.all()
        for obj in objs:
            for name, value in values.items():
                setattr(obj, name, value)
        self.model._save_objects(objs)
        return len(objs)
