"""Fixtures SQLite exclusivamente sintéticas; nenhuma rede ou perfil real."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import psr_source


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'synthetic.db'
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript('''
                CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, system_prompt TEXT);
                CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT,
                    content TEXT, timestamp REAL, tool_name TEXT, tool_calls TEXT, reasoning TEXT);
                INSERT INTO sessions VALUES ('s1', 'cli', 'excluded');
                INSERT INTO sessions VALUES ('s2', 'imported', 'excluded');
            ''')

    def add(self, mid, sid='s1', role='user', text='hello', timestamp=1.25,
            tool_name=None, tool_calls=None):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)',
                         (mid, sid, role, text, timestamp, tool_name, tool_calls, 'excluded'))

    def test_inventory_counts_metadata_without_loading_text(self):
        self.add(3, role='tool', timestamp=None)
        self.add(1, timestamp=2.5)
        self.add(2, sid='s2', role='assistant', timestamp=9.0)
        result = psr_source.inventory(self.path)
        self.assertEqual(result['total_sessions'], 2)
        self.assertEqual(result['total_events'], 3)
        self.assertEqual(result['events_by_role'], {'assistant': 1, 'tool': 1, 'user': 1})
        self.assertEqual((result['first_timestamp'], result['last_timestamp']), (2.5, 9.0))
        self.assertEqual(result['imported_sessions'], 1)
        self.assertIn('provided_database_only', result['source_scope'])
        json.dumps(result, allow_nan=False)

    def test_windows_all_roles_order_and_session_isolation(self):
        self.add(4, sid='s2', role='tool', text='result', tool_name='terminal')
        self.add(3, role='assistant', text=None, timestamp=None)
        self.add(1, role='user', text='request')
        self.add(2, role='custom', text='custom event')
        windows = list(psr_source.iter_windows(self.path, max_events=2))
        self.assertEqual([[e['event_id'] for e in w['events']] for w in windows],
                         [['1', '2'], ['3'], ['4']])
        self.assertEqual([w['session_ids'] for w in windows], [['s1'], ['s1'], ['s2']])
        event = windows[1]['events'][0]
        self.assertEqual(event['text'], '')
        self.assertIsNone(event['timestamp'])
        self.assertEqual(event['part'], 1)
        self.assertEqual(event['total_parts'], 1)
        self.assertEqual(event['content_sha256'], hashlib.sha256(b'').hexdigest())
        self.assertEqual(windows[-1]['events'][0]['tool_name'], 'terminal')
        self.assertEqual(windows, list(psr_source.iter_windows(self.path, max_events=2)))
        json.dumps(windows, allow_nan=False)

    def test_tool_calls_preserve_structured_content(self):
        calls = '[{"id":"call-1","function":{"name":"terminal","arguments":"{}"}}]'
        self.add(1, role='assistant', text=None, tool_calls=calls)
        event = list(psr_source.iter_windows(self.path))[0]['events'][0]
        self.assertEqual(json.loads(event['text']), {'content': None, 'tool_calls': json.loads(calls)})
        self.assertEqual(event['content_sha256'], hashlib.sha256(event['text'].encode()).hexdigest())

    def test_filter_precedes_content_decoding(self):
        self.add(1, sid='s2')
        self.add(2, sid='s1', text='selected')
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE messages SET content=CAST(x'80' AS TEXT) WHERE id=1")
        self.assertEqual(psr_source.inventory(self.path)['total_events'], 2)
        windows = list(psr_source.iter_windows(self.path, session_ids=['s1']))
        self.assertEqual([e['event_id'] for w in windows for e in w['events']], ['2'])
        self.assertEqual(list(psr_source.iter_windows(self.path, session_ids=[])), [])

    def test_long_events_split_without_loss_in_unicode_characters(self):
        text = 'á😀Z' * 19
        self.add(1, text=text)
        self.add(2, text='end')
        windows = list(psr_source.iter_windows(self.path, max_chars=10, max_events=2))
        self.assertTrue(all(sum(len(e['text']) for e in w['events']) <= 10 for w in windows))
        parts = [e for w in windows for e in w['events'] if e['event_id'] == '1']
        self.assertEqual(''.join(e['text'] for e in parts), text)
        self.assertEqual([e['part'] for e in parts], list(range(1, 7)))
        self.assertEqual({e['total_parts'] for e in parts}, {6})
        self.assertEqual({e['content_sha256'] for e in parts}, {hashlib.sha256(text.encode()).hexdigest()})
        self.assertTrue(all('event_split_across_windows' in w['limitations']
                            for w in windows if any(e['total_parts'] > 1 for e in w['events'])))
        ids = [w['window_id'] for w in windows]
        self.assertEqual(len(ids), len(set(ids)))
        self.add(3, text='new')
        self.assertEqual(ids[:-1], [w['window_id'] for w in psr_source.iter_windows(
            self.path, max_chars=10, max_events=2)][:len(ids)-1])

    def test_rejects_symlinks_for_database_and_sidecars(self):
        alias = self.path.with_name('alias.db')
        alias.symlink_to(self.path)
        with self.assertRaises(ValueError):
            psr_source.inventory(alias)
        for suffix in ('-wal', '-shm', '-journal'):
            sidecar = Path(str(self.path) + suffix)
            sidecar.symlink_to(self.path.with_name('missing'))
            try:
                with self.assertRaises(ValueError):
                    list(psr_source.iter_windows(self.path))
                with self.assertRaises(ValueError):
                    psr_source.inventory(self.path)
            finally:
                sidecar.unlink()

    def test_limits_reject_invalid_values(self):
        self.add(1)
        for key in ('max_events', 'max_chars'):
            for value in (0, -1, True, 1.5, '10'):
                with self.assertRaises(ValueError, msg=key):
                    list(psr_source.iter_windows(self.path, **{key: value}))

    def test_wal_snapshot_includes_committed_rows_excludes_later_writes(self):
        with closing(sqlite3.connect(self.path)) as writer:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            writer.execute('PRAGMA wal_autocheckpoint=0')
            for mid in range(1, 5):
                writer.execute('INSERT INTO messages(id, session_id, role, content) VALUES (?, ?, ?, ?)',
                               (mid, 's1', 'user', str(mid)))
            writer.commit()
            self.assertTrue(Path(str(self.path) + '-wal').is_file())
            self.assertEqual(psr_source.inventory(self.path)['total_events'], 4)
            stream = psr_source.iter_windows(self.path, max_events=1)
            first = next(stream)
            writer.execute("INSERT INTO messages(id,session_id,role,content) VALUES(5,'s1','tool','new')")
            writer.commit()
            ids = [e['event_id'] for w in [first, *stream] for e in w['events']]
            self.assertEqual(ids, ['1', '2', '3', '4'])
            self.assertEqual(psr_source.inventory(self.path)['total_events'], 5)

    def test_connection_closed_on_cancellation_and_content_error(self):
        self.add(1)
        self.add(2)
        real_connect = sqlite3.connect
        connections = []
        def connect(*args, **kwargs):
            self.assertTrue(kwargs['uri'])
            self.assertIn('?mode=ro', args[0])
            conn = real_connect(*args, **kwargs)
            connections.append(conn)
            return conn
        with patch.object(psr_source.sqlite3, 'connect', side_effect=connect):
            stream = psr_source.iter_windows(self.path, max_events=1)
            next(stream)
            conn = connections[-1]
            self.assertEqual(conn.execute('PRAGMA query_only').fetchone()[0], 1)
            self.assertTrue(conn.in_transaction)
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute('CREATE TABLE forbidden(x)')
            stream.close()
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute('SELECT 1')
            psr_source.inventory(self.path)
            with self.assertRaises(sqlite3.ProgrammingError):
                connections[-1].execute('SELECT 1')
        with closing(real_connect(self.path)) as conn, conn:
            conn.execute("UPDATE messages SET content=CAST(x'80' AS TEXT)")
        with patch.object(psr_source.sqlite3, 'connect', side_effect=connect):
            with self.assertRaises(sqlite3.OperationalError):
                list(psr_source.iter_windows(self.path))
            with self.assertRaises(sqlite3.ProgrammingError):
                connections[-1].execute('SELECT 1')

    def test_data_schema_and_database_bytes_preserved(self):
        self.add(1, role='tool', text='result')
        before = self.path.read_bytes()
        with closing(sqlite3.connect(self.path)) as conn:
            logical_before = list(conn.iterdump())
        psr_source.inventory(self.path)
        list(psr_source.iter_windows(self.path))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(list(conn.iterdump()), logical_before)
        self.assertEqual(self.path.read_bytes(), before)

    def test_sql_projection_excludes_private_columns_and_inventory_text(self):
        self.add(1)
        real_connect = sqlite3.connect
        text_allowed = False
        def authorize(action, table, column, *_):
            if action == sqlite3.SQLITE_READ:
                forbidden = {'reasoning', 'system_prompt', 'credentials', 'config'}
                if not text_allowed:
                    forbidden |= {'content', 'tool_calls'}
                if column in forbidden:
                    return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        def connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            conn.set_authorizer(authorize)
            return conn
        with patch.object(psr_source.sqlite3, 'connect', side_effect=connect):
            self.assertEqual(psr_source.inventory(self.path)['total_events'], 1)
            text_allowed = True
            self.assertEqual(len(list(psr_source.iter_windows(self.path))), 1)

    def test_optional_metadata_absent_and_empty_database(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript('DROP TABLE messages; DROP TABLE sessions;'
                               'CREATE TABLE sessions(id TEXT);'
                               'CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id TEXT,role TEXT,content TEXT);')
        result = psr_source.inventory(self.path)
        self.assertEqual(result['total_events'], 0)
        self.assertIsNone(result['imported_sessions'])
        self.assertIsNone(result['first_timestamp'])
        self.assertEqual(list(psr_source.iter_windows(self.path)), [])
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("INSERT INTO messages VALUES(1,'orphan','tool','payload')")
        event = list(psr_source.iter_windows(self.path))[0]['events'][0]
        self.assertEqual(event['text'], 'payload')
        self.assertIsNone(event['timestamp'])
        self.assertIsNone(event['tool_name'])

    def test_timestamps_are_finite_floats_or_null(self):
        self.add(1, timestamp='invalid')
        self.add(2, timestamp=float('inf'))
        self.add(3, timestamp=7)
        events = [e for w in psr_source.iter_windows(self.path) for e in w['events']]
        self.assertEqual([e['timestamp'] for e in events], [None, None, 7.0])
        self.assertIs(type(events[-1]['timestamp']), float)
        result = psr_source.inventory(self.path)
        self.assertEqual((result['first_timestamp'], result['last_timestamp']), (7.0, 7.0))
        json.dumps([result, events], allow_nan=False)


if __name__ == '__main__':
    unittest.main()
