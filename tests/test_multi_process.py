"""マルチプロセス（CGI 想定）・マルチスレッドでの同時アクセスのテスト"""
import multiprocessing
import threading

import shelflet
from shelflet import AutoField, CharField, Model


class ProcessItem(Model):
    seq = AutoField()
    name = CharField()
    db_file = "process_item.db"


class CGIItem(Model):
    id = AutoField()  # AutoField を主キーとして使うパターン
    name = CharField()
    db_file = "cgi_item.db"


def _process_worker(base_dir, proc_id, count):
    shelflet.Model.base_dir = base_dir
    for i in range(count):
        ProcessItem(name=f"proc-{proc_id}-{i}").save()
        ProcessItem.all()  # 読み書きを混在させる


def _cgi_worker(base_dir, proc_id, count):
    shelflet.Model.base_dir = base_dir
    for i in range(count):
        CGIItem(name=f"cgi-{proc_id}-{i}").save()


def _run_processes(target, base_dir, procs, count):
    ps = [multiprocessing.Process(target=target, args=(base_dir, i, count)) for i in range(procs)]
    for p in ps:
        p.start()
    for p in ps:
        p.join(120)
        assert p.exitcode == 0


def test_multi_process_no_data_loss_and_unique_autofield(db_dir):
    _run_processes(_process_worker, db_dir, procs=4, count=10)
    items = ProcessItem.all()
    assert len(items) == 40
    seqs = sorted(o.seq for o in items)
    assert seqs == list(range(1, 41))


def test_cgi_autofield_primary_key(db_dir):
    _run_processes(_cgi_worker, db_dir, procs=4, count=10)
    items = CGIItem.all()
    assert len(items) == 40
    assert len({o.id for o in items}) == 40
    assert CGIItem.get_by_id(1) is not None


def test_multi_thread_no_data_loss(db_dir):
    def worker(tid):
        for i in range(20):
            ProcessItem(name=f"thread-{tid}-{i}").save()
            ProcessItem.all()

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    items = ProcessItem.all()
    assert len(items) == 100
    assert len({o.seq for o in items}) == 100
