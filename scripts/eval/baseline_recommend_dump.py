"""시험 문서 표지 글자 덤프 — 실행: PYTHONPATH=. python scripts/eval/baseline_recommend_dump.py data/index/upload-test > covers.json"""
import glob, json, sys
from app.registration.judge import first_page_text
out = {}
for p in sorted(glob.glob(sys.argv[1].rstrip('/') + '/**/*.pdf', recursive=True)):
    t, scanned = first_page_text(open(p, 'rb').read(), None)
    out[p.replace(sys.argv[1].rstrip('/') + '/', '')] = (t or '')[:1500]
print(json.dumps(out, ensure_ascii=False))
