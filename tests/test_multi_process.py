import multiprocessing
import os
import time
from shelflet import Model, CharField

class ProcessTest(Model):
    name = CharField()
    db_file = 'process_test.db'

def worker(proc_id, count):
    # 各プロセスでモデルを初期化（あるいは単にsaveを呼ぶ）
    try:
        # multiprocessing環境ではロックが共有されないため、ここで問題が起きるはず
        for i in range(count):
            obj = ProcessTest(name=f"proc-{proc_id}-{i}")
            obj.save()
            if i % 5 == 0:
                print(f"Process {proc_id}: saved {i} objects.")
    except Exception as e:
        print(f"Process {proc_id} failed: {e}")

def run_test():
    # クリーンアップ
    for f in ['process_test.db', 'process_test.db.bak', 'process_test.db.dat', 'process_test.db.dir']:
        if os.path.exists(f):
            os.remove(f)
    
    num_procs = 3
    objs_per_proc = 10
    processes = []
    
    print(f"Starting {num_procs} processes...")
    start_time = time.time()
    for i in range(num_procs):
        p = multiprocessing.Process(target=worker, args=(i, objs_per_proc))
        processes.append(p)
        p.start()
        
    for p in processes:
        p.join()
    
    end_time = time.time()
    
    final_objs = ProcessTest.all()
    print(f"\nTest finished in {end_time - start_time:.2f} seconds")
    print(f"Expected objects: {num_procs * objs_per_proc}")
    print(f"Actual objects: {len(final_objs)}")
    
    if len(final_objs) == num_procs * objs_per_proc:
        print("SUCCESS: Multi-process access worked (unexpectedly).")
    else:
        print("WARNING: Data loss or corruption detected in multi-process environment.")

if __name__ == "__main__":
    run_test()
