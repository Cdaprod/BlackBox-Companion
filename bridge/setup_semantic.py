"""Provision only local retrieval configuration; never print or rotate existing credentials."""
import argparse
import os
from pathlib import Path
import re
import secrets


def configure(directory,photos_profile='container'):
    directory=Path(directory)
    main=directory/'.env'
    if not main.is_file():raise ValueError('Configure the existing Companion .env first')
    private=directory/'.env.qdrant'
    if private.exists():
        values=dict(line.split('=',1) for line in private.read_text().splitlines() if '=' in line and not line.startswith('#'))
        key=values.get('QDRANT__SERVICE__API_KEY','')
        if not re.fullmatch(r'[A-Za-z0-9_-]{32,}',key):raise ValueError('Existing vector credential requires operator review')
    else:
        key=secrets.token_urlsafe(48)
        fd=os.open(private,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as output:output.write('QDRANT__SERVICE__API_KEY='+key+'\n')
    settings={'QDRANT_API_KEY':key,'QDRANT_URL':'http://qdrant:6333','VECTOR_INDEX':'qdrant','OLLAMA_QUERY_URL':'http://query-ollama:11434','PHOTOS_VISION_PROFILE':photos_profile}
    lines=main.read_text().splitlines()
    lines=[line for line in lines if line.partition('=')[0] not in settings]
    lines.extend(k+'='+v for k,v in settings.items())
    main.write_text('\n'.join(lines)+'\n');main.chmod(0o600);private.chmod(0o600)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--photos-profile',choices=['container','host'],default='container')
    args=parser.parse_args()
    configure(Path(__file__).parent,args.photos_profile)
    print('Private retrieval configuration ready. Existing account credentials preserved.')
    print('Start with: docker compose -f bridge/compose.yaml --profile semantic up -d --build')
