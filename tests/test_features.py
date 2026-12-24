"""v1.2.0 の不具合修正・新機能のテスト"""
import json
import os
import warnings
from datetime import date, datetime, time

import pytest

import shelflet
from shelflet import (
    AutoField, BooleanField, CharField, DateField, DateTimeField, DoesNotExist, EmailField,
    FieldError, FloatField, ForeignKey, IntegerField, JSONField, ManyToManyField, Model,
    MultipleObjectsReturned, ProtectedError, TextField, TimeField, _safe_shelve_open,
)


# --- テスト用モデル ---
class FCustomer(Model):
    name = CharField(required=True, max_length=20)
    email = EmailField(unique=True)
    age = IntegerField(min_value=0, max_value=150)
    rank = CharField(choices=["gold", "silver", "bronze"])
    tags = JSONField(default=list)
    created_at = DateTimeField(auto_now_add=True)
    updated_at = DateTimeField(auto_now=True)


class FOrder(Model):
    customer = ForeignKey(FCustomer, backref="orders", on_delete="protect")
    total = FloatField(min_value=0)
    ordered_on = DateField()


class FNote(Model):
    customer = ForeignKey(FCustomer, backref="notes", on_delete="set_null")
    body = TextField()


class FCategory(Model):
    name = CharField()
    parent = ForeignKey("self", backref="children", on_delete="cascade")


class FArticle(Model):
    title = CharField()
    author = ForeignKey("FWriter", backref="articles")   # 後で定義されるモデルを文字列で参照
    related = ManyToManyField("self")


class FWriter(Model):
    name = CharField()


class FTimestamped(Model):
    __abstract__ = True
    created_at = DateTimeField(auto_now_add=True)


class FPost(FTimestamped):
    title = CharField(required=True)


class FCounterA(Model):
    no = AutoField()


class FCounterB(Model):
    no = AutoField()


class FShift(Model):
    start = TimeField()
    flag = BooleanField(default=False)

    def clean(self):
        if self.flag and self.start is None:
            raise ValueError("flag が True の場合 start は必須です")


# --- 不具合修正の回帰テスト ---
class TestRegressions:
    def test_default_db_file_is_per_model(self, db_dir):
        class RgA(Model):
            name = CharField(required=True)

        class RgB(Model):
            title = CharField(required=True)

        RgA(name="a").save()
        RgB(title="b").save()
        assert [o.name for o in RgA.all()] == ["a"]
        assert [o.title for o in RgB.all()] == ["b"]
        assert RgA.db_file == "rga.db"

    def test_legacy_default_db_warns(self, db_dir):
        with _safe_shelve_open(os.path.join(db_dir, "data.db")) as db:
            db["x"] = {"id": "x"}

        class RgLegacy(Model):
            name = CharField()

        with pytest.warns(UserWarning, match="data.db"):
            RgLegacy.get_db_path()

    def test_charfield_max_length_allows_none(self, db_dir):
        c = FCustomer(name="x")
        assert c.email is None
        with pytest.raises(ValueError):
            FCustomer(name="x" * 21)

    def test_floatfield_accepts_int(self, db_dir):
        o = FOrder(total=100)
        assert o.total == 100.0 and isinstance(o.total, float)
        with pytest.raises(TypeError):
            FOrder(total=True)

    def test_integerfield_rejects_bool(self, db_dir):
        with pytest.raises(TypeError):
            FCustomer(name="x", age=True)

    def test_string_dates_are_converted(self, db_dir):
        o = FOrder(ordered_on="2025-01-02")
        assert o.ordered_on == date(2025, 1, 2)
        o2 = FOrder(ordered_on=datetime(2025, 1, 2, 10, 0))
        assert o2.ordered_on == date(2025, 1, 2)

    def test_validation_on_save(self, db_dir):
        c = FCustomer(name="ok")
        c.name = 123
        with pytest.raises(TypeError):
            c.save()
        c.name = None
        with pytest.raises(ValueError):
            c.save()

    def test_unknown_field_raises(self, db_dir):
        with pytest.raises(TypeError):
            FCustomer(name="x", nmae="typo")

    def test_cache_cleared_with_database(self, db_dir):
        FWriter.open(index=True)
        try:
            FWriter(name="a").save()
            FWriter.clear_database()
            assert FWriter.all() == []
        finally:
            FWriter.open(index=False)

    def test_cache_objects_are_isolated(self, db_dir):
        FWriter.open(index=True)
        try:
            w = FWriter(name="a").save()
            loaded = FWriter.get_by_id(w.id)
            loaded.name = "changed but not saved"
            assert FWriter.get_by_id(w.id).name == "a"
        finally:
            FWriter.open(index=False)

    def test_sort_with_none_values(self, db_dir):
        FCustomer(name="a", age=30).save()
        FCustomer(name="b").save()
        FCustomer(name="c", age=10).save()
        assert [c.name for c in FCustomer.all(order_by="age")] == ["c", "a", "b"]

    def test_dangling_relations_load_as_none(self, db_dir):
        w = FWriter(name="w").save()
        a1 = FArticle(title="1").save()
        a2 = FArticle(title="2", author=w, related=[a1]).save()
        with _safe_shelve_open(FWriter.get_db_path()) as db:
            del db[w.id]
        with _safe_shelve_open(FArticle.get_db_path()) as db:
            del db[a1.id]
        loaded = FArticle.get_by_id(a2.id)
        assert loaded.author is None
        assert loaded.related == []

    def test_autofield_is_per_model(self, db_dir):
        assert FCounterA().save().no == 1
        assert FCounterB().save().no == 1
        assert FCounterA().save().no == 2

    def test_autofield_explicit_value_advances_counter(self, db_dir):
        FCounterA().save()
        FCounterA(no=10).save()
        assert FCounterA().no == 11

    def test_autofield_continues_from_existing_data(self, db_dir):
        FCounterA().save()
        FCounterA().save()
        os.remove(FCounterA.get_db_path() + ".counter")  # 旧バージョンからの移行を想定
        assert FCounterA().no == 3

    def test_equality_by_id(self, db_dir):
        w = FWriter(name="w").save()
        assert FWriter.get_by_id(w.id) == w
        assert len({w, FWriter.get_by_id(w.id)}) == 1

    def test_creates_base_dir(self, tmp_path):
        original = Model.base_dir
        Model.base_dir = str(tmp_path / "nested" / "dir")
        try:
            FWriter(name="x").save()
            assert len(FWriter.all()) == 1
        finally:
            Model.base_dir = original


# --- 新機能 ---
class TestFieldOptions:
    def test_min_max_and_choices(self, db_dir):
        with pytest.raises(ValueError):
            FCustomer(name="x", age=-1)
        with pytest.raises(ValueError):
            FCustomer(name="x", rank="platinum")
        assert FCustomer(name="x", rank="gold").rank == "gold"

    def test_validators(self, db_dir):
        class VModel(Model):
            code = CharField(validators=[lambda v: v.isupper()])

        assert VModel(code="ABC").code == "ABC"
        with pytest.raises(ValueError):
            VModel(code="abc")

    def test_email(self, db_dir):
        FCustomer(name="x", email="a@example.com")
        with pytest.raises(ValueError):
            FCustomer(name="x", email="not-an-email")

    def test_json_field(self, db_dir):
        c = FCustomer(name="x", tags=["a", {"k": 1}]).save()
        assert FCustomer.get_by_id(c.id).tags == ["a", {"k": 1}]
        assert FCustomer(name="y").tags == []
        with pytest.raises(TypeError):
            FCustomer(name="x", tags={1, 2})

    def test_auto_now(self, db_dir):
        c = FCustomer(name="x").save()
        assert isinstance(c.created_at, datetime)
        first_update = c.updated_at
        c.save()
        assert c.updated_at >= first_update

    def test_model_clean(self, db_dir):
        with pytest.raises(ValueError):
            FShift(flag=True).save()
        FShift(flag=True, start=time(9, 0)).save()

    def test_abstract_inheritance(self, db_dir):
        p = FPost(title="hello").save()
        assert set(FPost._fields) == {"created_at", "title"}
        assert isinstance(FPost.get_by_id(p.id).created_at, datetime)
        with pytest.raises(TypeError):
            FTimestamped()


class TestQueries:
    @pytest.fixture
    def customers(self, db_dir):
        data = [("Alice", 30, "gold"), ("Bob", 17, "silver"), ("Carol", 45, "gold"), ("Dave", None, None)]
        return [FCustomer(name=n, age=a, rank=r).save() for n, a, r in data]

    def test_lookups(self, customers):
        assert {c.name for c in FCustomer.where(age__gte=30)} == {"Alice", "Carol"}
        assert {c.name for c in FCustomer.where(age__lt=30)} == {"Bob"}
        assert {c.name for c in FCustomer.where(name__in=["Bob", "Dave"])} == {"Bob", "Dave"}
        assert {c.name for c in FCustomer.where(name__icontains="AR")} == {"Carol"}
        assert {c.name for c in FCustomer.where(name__startswith="A")} == {"Alice"}
        assert {c.name for c in FCustomer.where(age__isnull=True)} == {"Dave"}
        assert {c.name for c in FCustomer.where(rank__ne="gold")} == {"Bob", "Dave"}
        assert {c.name for c in FCustomer.where(name__regex=r"^[AB]")} == {"Alice", "Bob"}

    def test_unknown_field_in_where(self, customers):
        with pytest.raises(FieldError):
            FCustomer.where(agee=1)
        with pytest.raises(FieldError):
            FCustomer.all(order_by="nope")

    def test_query_chain(self, customers):
        q = FCustomer.query().where(rank="gold").order_by("-age")
        assert [c.name for c in q] == ["Carol", "Alice"]
        assert q.count() == 2
        assert q.first().name == "Carol"
        assert FCustomer.query().exclude(rank="gold").order_by("name").values("name") == [
            {"name": "Bob"}, {"name": "Dave"}]
        assert [c.name for c in FCustomer.query().order_by("name").offset(1).limit(2)] == ["Bob", "Carol"]

    def test_multi_key_order(self, customers):
        names = [c.name for c in FCustomer.all(order_by=["rank", "-age"])]
        assert names == ["Carol", "Alice", "Bob", "Dave"]

    def test_get_first_count_exists(self, customers):
        assert FCustomer.get(name="Bob").age == 17
        assert FCustomer.get(name="Nobody") is None
        with pytest.raises(MultipleObjectsReturned):
            FCustomer.get(rank="gold")
        assert FCustomer.first(order_by="age").name == "Bob"
        assert FCustomer.count() == 4
        assert FCustomer.count(rank="gold") == 2
        assert FCustomer.exists(name="Alice")
        assert not FCustomer.exists(name="Zed")

    def test_update_and_delete_query(self, customers):
        assert FCustomer.query().where(rank="gold").update(rank="silver") == 2
        assert FCustomer.count(rank="silver") == 3
        assert FCustomer.query().where(age__isnull=True).delete() == 1
        assert FCustomer.count() == 3

    def test_date_lookup_with_string(self, db_dir):
        FOrder(ordered_on=date(2025, 1, 1)).save()
        FOrder(ordered_on=date(2025, 6, 1)).save()
        assert len(FOrder.where(ordered_on__gte="2025-03-01")) == 1


class TestRelations:
    def test_on_delete_protect(self, db_dir):
        c = FCustomer(name="x").save()
        FOrder(customer=c, total=10.0).save()
        with pytest.raises(ProtectedError):
            c.delete()
        assert FCustomer.exists(id=c.id)

    def test_on_delete_set_null(self, db_dir):
        c = FCustomer(name="x").save()
        n = FNote(customer=c, body="memo").save()
        c.delete()
        assert FNote.get_by_id(n.id).customer is None

    def test_self_reference_cascade(self, db_dir):
        root = FCategory(name="root").save()
        child = FCategory(name="child", parent=root).save()
        FCategory(name="grandchild", parent=child).save()
        assert [c.name for c in root.children()] == ["child"]
        root.delete()
        assert FCategory.count() == 0

    def test_string_reference_and_backref(self, db_dir):
        w = FWriter(name="w").save()
        a = FArticle(title="t", author=w).save()
        assert FArticle.get_by_id(a.id).author == w
        assert w.articles() == [a]
        assert FArticle.where(author=w.id) == [a]  # ID でも検索できる

    def test_m2m_lookup_and_cleanup(self, db_dir):
        a1 = FArticle(title="1").save()
        a2 = FArticle(title="2", related=[a1]).save()
        assert FArticle.where(related__contains=a1) == [a2]
        a1.delete()
        assert FArticle.get_by_id(a2.id).related == []

    def test_refresh(self, db_dir):
        w = FWriter(name="before").save()
        other = FWriter.get_by_id(w.id)
        other.name = "after"
        other.save()
        assert w.refresh().name == "after"
        w.delete()
        with pytest.raises(DoesNotExist):
            w.refresh()


class TestBulkAndAtomic:
    def test_create_and_bulk_create(self, db_dir):
        FWriter.create(name="solo")
        FWriter.bulk_create([FWriter(name=f"w{i}") for i in range(50)])
        assert FWriter.count() == 51

    def test_bulk_create_unique_within_batch(self, db_dir):
        with pytest.raises(ValueError):
            FCustomer.bulk_create([FCustomer(name="a", email="x@example.com"),
                                   FCustomer(name="b", email="x@example.com")])
        assert FCustomer.count() == 0

    def test_get_or_create(self, db_dir):
        w, created = FWriter.get_or_create(name="x")
        assert created
        w2, created2 = FWriter.get_or_create(name="x")
        assert not created2 and w2 == w

    def test_exclusive_block(self, db_dir):
        c = FCustomer(name="x", age=1).save()
        with FCustomer.exclusive():
            obj = FCustomer.get_by_id(c.id)
            obj.age += 1
            obj.save()
        assert FCustomer.get_by_id(c.id).age == 2

    def test_import_json_clear_and_validation(self, db_dir, tmp_path):
        w = FWriter(name="w").save()
        FArticle(title="a", author=w).save()
        path = tmp_path / "articles.json"
        FArticle.export_json(path)
        FArticle(title="extra").save()
        assert FArticle.import_json(path, clear=True) == 1
        loaded = FArticle.all()
        assert [a.title for a in loaded] == ["a"]
        assert loaded[0].author == w

        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        with pytest.raises(ValueError):
            FArticle.import_json(bad)


def test_version():
    assert shelflet.__version__ == "1.2.0"
