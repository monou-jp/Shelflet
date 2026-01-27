import os
import time
from shelflet import Model, CharField, AutoField
import threading
import urllib.request
import urllib.parse

# テスト用の設定
BASE_URL = "http://localhost:8080"

def test_xss():
    print("--- XSS脆弱性のテスト ---")
    # このテストはサーバーが起動している必要がある
    pass

def test_auth_bypass():
    print("--- 認証バイパスのテスト ---")
    req = urllib.request.Request(f"{BASE_URL}/")
    req.add_header("Cookie", "auth=ok")
    try:
        with urllib.request.urlopen(req) as response:
            body = response.read().decode('utf-8')
            if "管理画面" in body:
                print("[!] 脆弱性あり: Cookieの偽造により認証をバイパスできました。")
            else:
                print("[ ] 認証バイパスできませんでした。")
    except Exception as e:
        print(f"[ ] サーバーに接続できませんでした（サーバーが起動していない可能性があります）: {e}")

def test_autofield_race_condition():
    print("--- AutoField의竞合状態テスト ---")
    
    # Set base directory for test
    test_dir = os.path.join(os.getcwd(), "tests", "data_vuln")
    os.makedirs(test_dir, exist_ok=True)
    Model.base_dir = test_dir

    class TestModel(Model):
        id_num = AutoField()
        name = CharField()
        db_file = "test_race.db"

    # ファイルをクリア
    TestModel.clear_database()
    
    # クラス変数をリセット（別のスレッドで初期化される可能性があるため）
    AutoField._counter = 0
    AutoField._counter_initialized = False

    def create_objs():
        for i in range(20):
            TestModel(name=f"test{i}").save()
            
    threads = []
    for i in range(5):
        t = threading.Thread(target=create_objs)
        threads.append(t)
        t.start()
        
    for t in threads:
        t.join()
        
    ids = [obj.id_num for obj in TestModel.all()]
    print(f"生成されたID数: {len(ids)}")
    unique_ids = set(ids)
    if len(ids) != len(unique_ids):
        print(f"[!] 脆弱性あり: 重複したIDが生成されました。({len(ids)}件中 {len(unique_ids)}件がユニーク)")
    else:
        print("[ ] IDの重複は発生しませんでした。")

    # 後片付け
    TestModel.clear_database()
    try:
        import shutil
        shutil.rmtree(test_dir)
    except:
        pass

if __name__ == "__main__":
    test_autofield_race_condition()
    test_auth_bypass()
