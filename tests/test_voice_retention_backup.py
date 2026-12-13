"""Verify pg_dump exclusions with synthetic tables, no network/production access."""
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(os.getenv('KINI_RUN_VOICE_DB_TESTS') != '1',
                               reason='owned disposable PostgreSQL opt-in')


def test_logical_backup_excludes_conversation_data_and_restores_business_row():
    # This verifies dump flags, not a full application/provider backup restore.
    label = 'kini.voice-backup-test=' + str(uuid4())
    cid = subprocess.check_output(['docker', 'run', '--detach', '--rm', '--network', 'none',
        '--label', label, '--tmpfs', '/var/lib/postgresql/data:rw',
        '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', 'postgres:16-alpine'], text=True).strip()
    def command(*args, input=None):
        return subprocess.run(['docker', 'exec', '-i', cid, *args], input=input,
                              capture_output=True, timeout=30, check=True).stdout
    try:
        for _ in range(40):
            if subprocess.run(['docker', 'exec', cid, 'pg_isready', '-U', 'postgres'],
                              capture_output=True, timeout=5).returncode == 0:
                break
            time.sleep(.25)
        else:
            raise RuntimeError('disposable_database_not_ready')
        command('psql', '-U', 'postgres', '-v', 'ON_ERROR_STOP=1', input=b'''
            CREATE SCHEMA kini_private;
            CREATE TABLE kini_private.inventory_items(id integer PRIMARY KEY, quantity integer);
            CREATE TABLE kini_private.conversation_sessions(id integer PRIMARY KEY);
            CREATE TABLE kini_private.conversation_turns(id integer PRIMARY KEY,session_id integer REFERENCES kini_private.conversation_sessions(id));
            CREATE TABLE kini_private.conversation_messages(id integer PRIMARY KEY,turn_id integer REFERENCES kini_private.conversation_turns(id),content text);
            INSERT INTO kini_private.inventory_items VALUES (1,7);
            INSERT INTO kini_private.conversation_sessions VALUES (1);
            INSERT INTO kini_private.conversation_turns VALUES (1,1);
            INSERT INTO kini_private.conversation_messages VALUES (1,1,'SYNTHETIC_NOT_PERSONAL');
        ''')
        flags = ['--exclude-table-data=kini_private.' + name for name in (
            'conversation_sessions', 'conversation_turns', 'conversation_messages')]
        dump = command('pg_dump', '-U', 'postgres', '--format=custom', '--no-owner', '--no-acl', *flags, 'postgres')
        assert dump.startswith(b'PGDMP')
        command('createdb', '-U', 'postgres', 'synthetic_restore')
        command('pg_restore', '-U', 'postgres', '--exit-on-error', '--no-owner', '--no-acl',
                '--dbname=synthetic_restore', input=dump)
        result = command('psql', '-U', 'postgres', '-d', 'synthetic_restore', '-Atc',
            'SELECT (SELECT quantity FROM kini_private.inventory_items WHERE id=1),'
            '(SELECT count(*) FROM kini_private.conversation_sessions),'
            '(SELECT count(*) FROM kini_private.conversation_turns),'
            '(SELECT count(*) FROM kini_private.conversation_messages)')
        assert result.strip() == b'7|0|0|0'
        guide = (Path(__file__).resolve().parents[1]/'docs/03_실행가이드/105_대화보관_삭제_운영적용.md').read_text(encoding='utf-8')
        assert all(flag in guide for flag in flags)
    finally:
        # Delete only the exact owned container created above, after label check.
        value = subprocess.check_output(['docker', 'inspect', '--format',
            '{{index .Config.Labels "kini.voice-backup-test"}}', cid], text=True).strip()
        assert value == label.split('=', 1)[1]
        subprocess.run(['docker', 'rm', '--force', cid], check=True, capture_output=True)
