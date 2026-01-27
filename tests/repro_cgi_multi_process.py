import multiprocessing
import os
import time
import sys

# プロジェクトルートをパスに追加
sys.path.append(os.getcwd())

from shelflet import Model, CharField, AutoField

class CGITestModel(Model):
    id = AutoField()
    name = CharField()
    db_file = 'cgi_test.db'

def worker(proc_id, count):
    try:
        for i in range(count):
            obj = CGITestModel(name=f"proc-{proc_id}-{i}")
            obj.save()
            # 頻繁にall()を呼んで読み書きが混在するようにする
            _ = CGITestModel.all()
    except Exception as e:
        import traceback
        print(f"Process {proc_id} failed: {e}")
        traceback.print_exc()

def run_test():
    # Set base directory for test
    test_dir = os.path.join(os.getcwd(), "tests", "data_cgi")
    os.makedirs(test_dir, exist_ok=True)
    Model.base_dir = test_dir

    # クリーンアップ
    CGITestModel.clear_database()
    
    num_procs = 5
    objs_per_proc = 20
    processes = []
    
    print(f"Starting {num_procs} processes (CGI simulation)...")
    start_time = time.time()
    for i in range(num_procs):
        p = multiprocessing.Process(target=worker, args=(i, objs_per_proc))
        processes.append(p)
        p.start()
        
    for p in processes:
        p.join()
    
    end_time = time.time()
    
    # 最終的な結果確認
    try:
        final_objs = CGITestModel.all()
        ids = [obj.id for obj in final_objs]
        unique_ids = set(ids)
        
        print(f"\nTest finished in {end_time - start_time:.2f} seconds")
        print(f"Expected objects: {num_procs * objs_per_proc}")
        print(f"Actual objects: {len(final_objs)}")
        print(f"Unique IDs: {len(unique_ids)}")
        
        if len(final_objs) == num_procs * objs_per_proc and len(unique_ids) == len(final_objs):
            print("SUCCESS: Multi-process access worked.")
        else:
            if len(unique_ids) != len(final_objs):
                print("FAILURE: ID duplication detected!")
            if len(final_objs) != num_procs * objs_per_proc:
                print("FAILURE: Data loss detected!")
    except Exception as e:
        print(f"Final check failed: {e}")
    finally:
        # 後片付け
        CGITestModel.clear_database()
        try:
            import shutil
            shutil.rmtree(test_dir)
        except:
            pass

if __name__ == "__main__":
    run_test()
