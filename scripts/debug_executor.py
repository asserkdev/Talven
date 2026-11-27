import sys, pathlib, tempfile
sys.path.insert(0, '.')
from src.core.executor import AutonomousExecutor

with tempfile.TemporaryDirectory() as d:
    ex = AutonomousExecutor(d)
    path = 'src/hello.py'
    content = 'def hello():\n    pass\n'
    tag = f'<write_file path="{path}">\n{content}\n</write_file>'
    print('Tag:', repr(tag[:80]))
    r = ex.execute(tag)
    f = pathlib.Path(d) / 'src' / 'hello.py'
    print('exists:', f.exists())
    print('files_written:', r.files_written)
    print('errors:', r.errors)
    if f.exists():
        print('[4] XML write_file: OK')
    else:
        print('[4] FAIL')
