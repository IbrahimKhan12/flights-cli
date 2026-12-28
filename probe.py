import datetime as dt, platform, subprocess, sys, time

CHILD = """import sys
sys.stdin.readline()
try:
    print("x", flush=True)
except OSError as e:
    sys.stderr.write(f"{e!r} errno={e.errno}")
import os; os._exit(0)"""
print(platform.system(), platform.python_version())
if sys.argv[1] == "pipe":
    p = subprocess.Popen([sys.executable, "-c", CHILD], stdin=-1, stdout=-1, stderr=-1)
    p.stdout.close()
    p.stdout = None
    print("closed pipe:", p.communicate(b"\n")[1].decode())
else:
    from flights_cli.query import Filters
    from flights_cli.sources.google_flights import source

    source.retry = lambda name, call, *a, **k: call()
    for _ in range(4):
        try:
            print("google:", len(source.search("SEA", "LAX", dt.date.today() + dt.timedelta(30), Filters())), "rows")
        except Exception as e:
            print("google:", type(e).__name__, str(e)[:150])
        time.sleep(4)
