"""Ingestão PSR SQLite somente leitura, sem persistência de conteúdo.

O escopo é apenas o banco fornecido, não a primeira instalação do Hermes.
Dados/esquema não são alterados; SQLite pode atualizar sidecars WAL/SHM.
"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import hashlib
import json
import stat

SOURCE_SCOPE = 'provided_database_only; available_source_does_not_prove_absolute_beginning'
_TIMESTAMP_SQL = ("CASE WHEN typeof(timestamp) IN ('integer','real') "
                  "AND abs(timestamp) <= 1.7976931348623157e308 "
                  "THEN CAST(timestamp AS REAL) ELSE NULL END")


@contextmanager
def _snapshot(db):
    path = Path(db).absolute()
    for candidate in (path, Path(str(path) + '-wal'), Path(str(path) + '-shm'), Path(str(path) + '-journal')):
        # Include parent symlinks; resolve() would hide the violation.
        if any(part.is_symlink() for part in (candidate, *candidate.parents)):
            raise ValueError('symlink_rejected')
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            if candidate == path:
                raise
            continue
        if not stat.S_ISREG(mode):
            raise ValueError('regular_file_required')
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        yield conn
    finally:
        conn.close()


def _columns(conn, table):
    return {row[1] for row in conn.execute('PRAGMA table_info(' + table + ')')}


def inventory(db: Path) -> dict:
    """Conta metadados; nunca seleciona content/tool_calls/reasoning/prompts."""
    with _snapshot(db) as conn:
        cols = _columns(conn, 'messages')
        session_cols = _columns(conn, 'sessions')
        stamps = conn.execute(f'SELECT min({_TIMESTAMP_SQL}), max({_TIMESTAMP_SQL}) FROM messages').fetchone() if 'timestamp' in cols else (None, None)
        imported = conn.execute("SELECT count(*) FROM sessions WHERE source = 'imported'").fetchone()[0] if 'source' in session_cols else None
        return {
            'total_sessions': conn.execute('SELECT count(*) FROM sessions').fetchone()[0],
            'total_events': conn.execute('SELECT count(*) FROM messages').fetchone()[0],
            'events_by_role': dict(conn.execute('SELECT role, count(*) FROM messages GROUP BY role')),
            'first_timestamp': stamps[0], 'last_timestamp': stamps[1],
            'imported_sessions': imported, 'source_scope': SOURCE_SCOPE,
        }


def _window(events):
    identity = json.dumps(events, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return {'window_id': hashlib.sha256(identity.encode('utf-8')).hexdigest(),
            'events': events, 'session_ids': [events[0]['session_id']],
            'limitations': ['event_split_across_windows'] if any(e['total_parts'] > 1 for e in events) else []}


def iter_windows(db: Path, session_ids=None, max_events=24, max_chars=14000):
    """Entrega janelas por sessão, em ordem crescente dos IDs originais.

    max_chars limita a soma de caracteres de text, não JSON/tokens/RAM total.
    Partes são 1-based e compartilham o hash do texto completo; concatenar
    text por event_id/part recompõe a mensagem projetada sem perda.
    O chamador que interrompe antecipadamente deve chamar generator.close().
    """
    if any(type(limit) is not int or limit <= 0 for limit in (max_events, max_chars)):
        raise ValueError('limits_must_be_positive_integers')
    selected = None if session_ids is None else tuple(dict.fromkeys(session_ids))
    if selected == ():
        return
    with _snapshot(db) as conn:
        cols = _columns(conn, 'messages')
        stamp = _TIMESTAMP_SQL if 'timestamp' in cols else 'NULL'
        tool = 'tool_name' if 'tool_name' in cols else 'NULL'
        calls = 'tool_calls' if 'tool_calls' in cols else 'NULL'
        where = '' if selected is None else ' WHERE session_id IN (' + ','.join('?' for _ in selected) + ')'
        events = []
        for mid, sid, role, text, ts, name, tool_calls in conn.execute(
                f'SELECT id, session_id, role, content, {stamp}, {tool}, {calls} FROM messages' + where + ' ORDER BY id', selected or ()):
            if events and (events[0]['session_id'] != str(sid) or len(events) >= max_events):
                yield _window(events)
                events = []
            if tool_calls is not None:
                try:
                    structured_calls = json.loads(tool_calls)
                except (ValueError, TypeError):
                    structured_calls = tool_calls
                text = json.dumps({'content': text, 'tool_calls': structured_calls},
                                  ensure_ascii=False, sort_keys=True, separators=(',', ':'))
            else:
                text = '' if text is None else str(text)
            digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
            total_parts = max(1, (len(text) + max_chars - 1) // max_chars)
            for index in range(total_parts):
                chunk = text[index * max_chars:(index + 1) * max_chars]
                if events and (len(events) >= max_events or sum(len(e['text']) for e in events) + len(chunk) > max_chars):
                    yield _window(events)
                    events = []
                events.append({'event_id': str(mid), 'session_id': str(sid), 'role': str(role),
                               'text': chunk, 'timestamp': ts, 'tool_name': name,
                               'content_sha256': digest,
                               'part': index + 1, 'total_parts': total_parts})
        if events:
            yield _window(events)
