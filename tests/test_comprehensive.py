import os
import unittest
import threading
import multiprocessing
import time
from datetime import datetime, date, time as dtime
import shutil
import shelflet
import secrets
from shelflet import (
    Model, Field, AutoField, IntegerField, FloatField, CharField,
    TextField, BooleanField, DateTimeField, DateField, TimeField,
    ForeignKey, ManyToManyField, _safe_shelve_open
)

# --- Test Models ---

class Author(Model):
    name = CharField(required=True, unique=True)
    db_file = "test_comprehensive_author.db"

class Book(Model):
    title = CharField(required=True)
    author = ForeignKey(Author, backref="books", on_delete="cascade")
    tags = ManyToManyField(Author, backref="tagged_books") # Dummy relation for M2M test
    db_file = "test_comprehensive_book.db"

class AllFields(Model):
    auto = AutoField()
    integer = IntegerField(required=True)
    floating = FloatField(default=0.0)
    string = CharField(max_length=10)
    text = TextField()
    boolean = BooleanField()
    dt = DateTimeField()
    d = DateField()
    t = TimeField()
    unique_val = IntegerField(unique=True)
    db_file = "test_comprehensive_all.db"

# --- Multiprocess Workers ---

def mp_worker(name, test_dir):
    """Top-level function for multiprocessing pickling."""
    # Each process needs its own handle, and shelflet's safe_open handles it.
    shelflet.Model.base_dir = test_dir
    for i in range(5):
        try:
            a = Author(name=f"Proc_{name}_{i}")
            a.save()
        except Exception as e:
            pass

class ComprehensiveTestSuite(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # Set base directory for tests
        cls.test_dir = os.path.join(os.getcwd(), "tests", "data")
        os.makedirs(cls.test_dir, exist_ok=True)
        shelflet.Model.base_dir = cls.test_dir
        # Ensure clean state
        cls.cleanup_files()

    @classmethod
    def tearDownClass(cls):
        cls.cleanup_files()
        # Remove the test data directory if it's empty
        try:
            if not os.listdir(cls.test_dir):
                os.rmdir(cls.test_dir)
            else:
                # Force remove if requested or just leave it?
                # For clean repo, it's better to remove it.
                shutil.rmtree(cls.test_dir)
        except:
            pass

    @staticmethod
    def cleanup_files():
        Author.clear_database()
        Book.clear_database()
        AllFields.clear_database()

    def setUp(self):
        # Each test starts with a fresh state
        self.cleanup_files()
        Author.open(index=False)
        Book.open(index=False)
        AllFields.open(index=False)

    # --- 1. Validation & Unique Constraints ---

    def test_field_validation(self):
        # Required field
        with self.assertRaises(ValueError):
            Author(name=None).save()
        
        # Type validation
        with self.assertRaises(TypeError):
            AllFields(integer="not an int").save()
        
        # Max length
        with self.assertRaises(ValueError):
            AllFields(integer=1, string="too long string").save()

        # Date/Time ISO string parsing
        obj = AllFields(integer=1, dt="2023-01-01T12:00:00", d="2023-01-01", t="12:00:00")
        obj.save()
        # Retrieving from DB should return objects
        retrieved = AllFields.get_by_id(obj.id)
        self.assertIsInstance(retrieved.dt, datetime)
        self.assertIsInstance(retrieved.d, date)
        self.assertIsInstance(retrieved.t, dtime)

    def test_unique_constraint(self):
        Author(name="Unique").save()
        with self.assertRaises(ValueError):
            Author(name="Unique").save()
        
        # Unique constraint on update
        a2 = Author(name="Other")
        a2.save()
        a2.name = "Unique"
        with self.assertRaises(ValueError):
            a2.save()

    # --- 2. CRUD & Search ---

    def test_crud_operations(self):
        # Create
        a = Author(name="Writer")
        a.save()
        self.assertEqual(len(Author.all()), 1)

        # Read
        retrieved = Author.get_by_id(a.id)
        self.assertEqual(retrieved.name, "Writer")

        # Update
        retrieved.name = "Updated Writer"
        retrieved.save()
        self.assertEqual(Author.get_by_id(a.id).name, "Updated Writer")

        # Delete
        retrieved.delete()
        self.assertEqual(len(Author.all()), 0)

    def test_search_and_filter(self):
        Author(name="Alice").save()
        Author(name="Bob").save()
        Author(name="Charlie").save()

        self.assertEqual(len(Author.where(name="Alice")), 1)
        self.assertEqual(len(Author.filter(lambda x: x.name.startswith("C"))), 1)
        
        all_authors = Author.all(order_by="name")
        self.assertEqual(all_authors[0].name, "Alice")
        self.assertEqual(all_authors[-1].name, "Charlie")

    # --- 3. Relations & Backrefs ---

    def test_foreign_key_and_cascade(self):
        auth = Author(name="Auth")
        auth.save()
        book1 = Book(title="Book 1", author=auth)
        book1.save()
        book2 = Book(title="Book 2", author=auth)
        book2.save()

        # Backref
        self.assertEqual(len(auth.books()), 2)
        
        # Cascade delete
        auth.delete()
        self.assertEqual(len(Book.all()), 0)

    def test_many_to_many(self):
        a1 = Author(name="A1"); a1.save()
        a2 = Author(name="A2"); a2.save()
        b = Book(title="B", author=a1, tags=[a1, a2])
        b.save()

        self.assertEqual(len(b.tags), 2)
        # Backref for M2M
        self.assertEqual(len(a1.tagged_books()), 1)
        self.assertEqual(len(a2.tagged_books()), 1)

        # Remove from M2M
        b.tags = [a1]
        b.save()
        self.assertEqual(len(a2.tagged_books()), 0)

    # --- 4. Concurrency (Threads & Processes) ---

    def test_multithreaded_autofield(self):
        def worker():
            for i in range(10):
                AllFields(integer=i).save()

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads: t.start()
        for t in threads: t.join()

        objs = AllFields.all()
        self.assertEqual(len(objs), 50)
        ids = [o.auto for o in objs]
        self.assertEqual(len(set(ids)), 50) # All unique

    def test_multiprocess_locking(self):
        # This test checks if multiple processes can safely write to the same DB
        processes = [multiprocessing.Process(target=mp_worker, args=(i, self.test_dir)) for i in range(3)]
        for p in processes: p.start()
        for p in processes: p.join()

        self.assertEqual(len(Author.all()), 15)

    # --- 5. JSON Import/Export ---

    def test_json_interop(self):
        a = Author(name="JSON Author")
        a.save()
        AllFields(integer=100, dt=datetime(2023,1,1)).save()
        
        author_json = os.path.join(self.test_dir, "author.json")
        all_json = os.path.join(self.test_dir, "all.json")
        Author.export_json(author_json)
        AllFields.export_json(all_json)
        
        # Clear DB
        self.cleanup_files()
        
        Author.import_json(author_json)
        AllFields.import_json(all_json)
        
        self.assertEqual(Author.all()[0].name, "JSON Author")
        self.assertEqual(AllFields.all()[0].integer, 100)
        self.assertEqual(AllFields.all()[0].dt.year, 2023)
        
        if os.path.exists(author_json): os.remove(author_json)
        if os.path.exists(all_json): os.remove(all_json)

    # --- 6. Security & DB Integrity ---

    def test_safe_shelve_cleanup(self):
        # Verify that _safe_shelve_open releases lock even on error
        db_path = os.path.join(self.test_dir, "test_lock.db")
        lock_file = db_path + ".lock"
        if os.path.exists(lock_file): os.remove(lock_file)
        
        try:
            with _safe_shelve_open(db_path) as db:
                raise RuntimeError("Simulated error")
        except RuntimeError:
            pass
        
        # Should be able to open again immediately
        with _safe_shelve_open(db_path) as db:
            db["test"] = "ok"
        
        for ext in ["", ".lock", ".bak", ".dat", ".dir"]:
            full_path = db_path + ext
            if os.path.exists(full_path):
                try:
                    os.remove(full_path)
                except:
                    pass

if __name__ == "__main__":
    unittest.main()
