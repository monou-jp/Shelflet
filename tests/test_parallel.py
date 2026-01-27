import threading
import os
import time
from shelflet import Model, CharField

class ParallelTest(Model):
    name = CharField()
    db_file = 'parallel_test.db'

def worker(thread_id, count):
    try:
        for i in range(count):
            obj = ParallelTest(name=f"thread-{thread_id}-{i}")
            obj.save()
            # 読み込みも同時に行う
            all_objs = ParallelTest.all()
            if i % 10 == 0:
                print(f"Thread {thread_id}: saved {i} objects. Total in DB: {len(all_objs)}")
    except Exception as e:
        print(f"Thread {thread_id} failed: {e}")

def run_test():
    # クリーンアップ
    for f in ['parallel_test.db', 'parallel_test.db.bak', 'parallel_test.db.dat', 'parallel_test.db.dir']:
        if os.path.exists(f):
            os.remove(f)
    
    ParallelTest.open(index=False) # インデックスなしでテスト
    
    num_threads = 5
    objs_per_thread = 20
    threads = []
    
    start_time = time.time()
    for i in range(num_threads):
        t = threading.Thread(target=worker, args=(i, objs_per_thread))
        threads.append(t)
        t.start()
        
    for t in threads:
        t.join()
    
    end_time = time.time()
    
    final_objs = ParallelTest.all()
    print(f"\nTest finished in {end_time - start_time:.2f} seconds")
    print(f"Expected objects: {num_threads * objs_per_thread}")
    print(f"Actual objects: {len(final_objs)}")
    
    if len(final_objs) == num_threads * objs_per_thread:
        print("SUCCESS: No data loss detected in multi-threaded environment.")
    else:
        print("FAILURE: Data loss detected!")

if __name__ == "__main__":
    run_test()
