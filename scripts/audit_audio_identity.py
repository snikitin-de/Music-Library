"""Read-only identity audit using the web report's evidence engine."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from identity_service import run_audit, EXTENSIONS, STORAGE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--library', required=True)
    parser.add_argument('--out', default='reports/audio_identity.json')
    parser.add_argument('--only-file')
    parser.add_argument('--method', choices=['local','acoustid','combined'], default='local')
    parser.add_argument('--allow-network', action='store_true')
    parser.add_argument('--api-key', default=os.environ.get('ACOUSTID_API_KEY',''))
    parser.add_argument('--force', action='store_true')
    args = parser.parse_args()
    if args.method != 'local' and not args.allow_network:
        parser.error('Для сетевого распознавания требуется --allow-network.')
    library = Path(args.library).expanduser().resolve(strict=True)
    root = library/'Library' if (library/'Library').is_dir() else library
    paths = [Path(args.only_file).expanduser().resolve()] if args.only_file else [p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in EXTENSIONS
             and not any(part.casefold() in STORAGE for part in p.relative_to(root).parts[:-1])]
    payload = {'library':{'path':str(library),'tracks':[{'path':str(p),'name':p.name} for p in paths]}}
    files = [str(Path(args.only_file).expanduser().resolve())] if args.only_file else [t['path'] for t in payload['library']['tracks']]
    if not files:
        print('Музыкальные файлы не найдены.'); return 0
    if args.api_key:
        os.environ['ACOUSTID_API_KEY'] = args.api_key
    def segments(path):
        result = subprocess.run([sys.executable,str(Path(__file__).with_name('shazam_recognize.py')),'--file',str(path),'--segments'],capture_output=True,text=True,encoding='utf-8',timeout=180)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or 'Shazam недоступен.')
        return json.loads(result.stdout)['segments']
    body = {'files':files,'scope':'single' if args.only_file else 'filtered','method':args.method,'force':args.force,
            'confirm':'ALLOW_IDENTITY_LOOKUP' if args.allow_network else ''}
    result = run_audit(body,payload,library,Path(args.out).resolve(),shazam=segments)
    print(f"Проверка завершена. Обработано: {result['processed']}. JSON и CSV: {Path(args.out).resolve()}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
