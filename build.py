"""Build the Windows zip application from the three local, first-party sources."""
from pathlib import Path
import zipfile

BASE = Path(__file__).resolve().parent
OUTPUT = BASE / 'download' / 'SoundDrop.pyzw'
SOURCES = {
    'SoundDrop.pyw': '__main__.py',
    'multi.py': 'multi.py',
    'SoundDrop.html': 'SoundDrop.html',
}

def build():
    OUTPUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUTPUT, 'w') as package:
        for source, destination in SOURCES.items():
            data = (BASE / source).read_text(encoding='utf-8').encode('utf-8')
            if destination.endswith('.py'):
                compile(data, destination, 'exec')
            entry = zipfile.ZipInfo(destination, (2026, 12, 15, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            package.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(OUTPUT) as package:
        assert package.testzip() is None
        assert package.namelist() == list(SOURCES.values())
    print('Built', OUTPUT.name, OUTPUT.stat().st_size, 'bytes')

if __name__ == '__main__':
    build()
