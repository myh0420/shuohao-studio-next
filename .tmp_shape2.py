# -*- coding: utf-8 -*-
import json
from pathlib import Path
R = Path(r'E:\mayuh\AI\shuohao-studio-next\output\run-1797427721-5c72a912')
for d in ('', 'storyboard', 'outline', 'final'):
    p = R / d
    print('---', d or 'ROOT')
    for f in sorted(p.iterdir()):
        if f.is_file():
            print('   %-28s %8.1f KB' % (f.name, f.stat().st_size / 1024))
        else:
            print('   %-28s <dir>' % f.name)
sp = R / 'storyboard' / 'delivery-spec.json'
if sp.is_file():
    print('spec:', json.dumps(json.loads(sp.read_text(encoding='utf-8')), ensure_ascii=False)[:800])
