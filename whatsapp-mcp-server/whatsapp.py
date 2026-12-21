"""WhatsApp data access. Read queries never create an empty database."""
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from typing import Optional, Tuple

import requests
import audio

logger = logging.getLogger(__name__)
MESSAGES_DB_PATH = os.environ.get("WHATSAPP_MESSAGES_DB", str(
    Path(__file__).resolve().parent.parent / "whatsapp-bridge/store/messages.db"))
WHATSAPP_API_BASE_URL = os.environ.get("WHATSAPP_BRIDGE_URL")
BRIDGE_ENDPOINT_FILE = os.environ.get("WHATSAPP_BRIDGE_ENDPOINT_FILE")
REQUEST_TIMEOUT = 30
MEDIA_TYPES = {"image", "video", "audio", "document"}


def bridge_api_url():
    """Resolve on every request so MCP clients follow bridge restarts and port changes."""
    if WHATSAPP_API_BASE_URL:
        return WHATSAPP_API_BASE_URL.rstrip('/')
    path = Path(BRIDGE_ENDPOINT_FILE) if BRIDGE_ENDPOINT_FILE else Path(MESSAGES_DB_PATH).parent / 'bridge.json'
    try:
        endpoint = json.loads(path.read_text())
        url = endpoint['url']
        if not isinstance(url, str):
            raise ValueError('Invalid bridge endpoint URL')
        parsed = urlparse(url)
        if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or
                parsed.port is None or not 1 <= parsed.port <= 65535 or parsed.path != '/api' or
                parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('Invalid local bridge endpoint')
        return url
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise requests.ConnectionError(
            f'Cannot discover WhatsApp bridge from {path}. Start the updated bridge or set WHATSAPP_BRIDGE_URL.'
        ) from exc


@contextmanager
def database():
    uri = Path(MESSAGES_DB_PATH).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def pagination(limit, page):
    if not 1 <= limit <= 200 or page < 0:
        raise ValueError("limit must be 1..200 and page must be non-negative")
    return limit, limit * page


def date_value(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def message_dict(row):
    result = dict(row)
    result["is_from_me"] = bool(result["is_from_me"])
    result["timestamp"] = date_value(result["timestamp"])
    return result


MESSAGE_SELECT = """SELECT m.id, m.chat_jid, c.name AS chat_name, m.sender,
    m.content, m.timestamp, m.is_from_me, m.media_type, m.filename
    FROM messages m LEFT JOIN chats c ON c.jid = m.chat_jid"""
# julianday understands the offsets and fractional seconds stored by go-sqlite3.
MESSAGE_ORDER = "julianday(m.timestamp) DESC, m.rowid DESC"


def list_messages(after=None, before=None, sender_phone_number=None, chat_jid=None,
                  query=None, limit=20, page=0, include_context=True,
                  context_before=1, context_after=1, media_type=None, filename=None):
    page_args = pagination(limit, page)
    if not 0 <= context_before <= 20 or not 0 <= context_after <= 20:
        raise ValueError("context_before and context_after must be 0..20")
    clauses, args = [], []
    for value, operator in ((after, ">"), (before, "<")):
        if value:
            clauses.append(f"julianday(m.timestamp) {operator} julianday(?)")
            args.append(date_value(value))
    if sender_phone_number:
        clauses.append("(m.sender = ? OR m.sender = ?)")
        args.extend([sender_phone_number, sender_phone_number.split('@')[0] + '@s.whatsapp.net'])
    if chat_jid:
        clauses.append("m.chat_jid = ?")
        args.append(chat_jid)
    if query:
        clauses.append("m.content LIKE ?")
        args.append('%' + query + '%')
    if media_type:
        if media_type not in MEDIA_TYPES:
            raise ValueError("Unsupported media_type; use image, video, audio, or document")
        clauses.append("m.media_type = ?")
        args.append(media_type)
    if filename:
        clauses.append("m.filename LIKE ?")
        args.append('%' + filename + '%')
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    with database() as conn:
        rows = conn.execute(MESSAGE_SELECT + where + ' ORDER BY ' + MESSAGE_ORDER +
                            ' LIMIT ? OFFSET ?', [*args, *page_args]).fetchall()
    result = [message_dict(row) for row in rows]
    if include_context:
        for item in result:
            context = get_message_context(item['id'], context_before, context_after, item['chat_jid'])
            item['context'] = {key: context[key] for key in ('before', 'after')}
    return result


def get_message_context(message_id, before=5, after=5, chat_jid=None):
    if not 0 <= before <= 20 or not 0 <= after <= 20:
        raise ValueError("before and after must be 0..20")
    with database() as conn:
        args = [message_id]
        where = ' WHERE m.id = ?'
        if chat_jid:
            where += ' AND m.chat_jid = ?'
            args.append(chat_jid)
        targets = conn.execute(MESSAGE_SELECT + where + ' LIMIT 2', args).fetchall()
        if not targets:
            raise ValueError("Message not found in the selected chat")
        if len(targets) > 1:
            raise ValueError("Ambiguous message ID; specify chat_jid")
        target = targets[0]
        rowid = conn.execute('SELECT rowid FROM messages WHERE id=? AND chat_jid=?',
                             (message_id, target['chat_jid'])).fetchone()[0]
        result = {'message': message_dict(target)}
        for name, op, direction, count in (('before', '<', 'DESC', before), ('after', '>', 'ASC', after)):
            rows = conn.execute(MESSAGE_SELECT + f""" WHERE m.chat_jid = ? AND
                (julianday(m.timestamp), m.rowid) {op} (julianday(?), ?)
                ORDER BY julianday(m.timestamp) {direction}, m.rowid {direction} LIMIT ?""",
                (target['chat_jid'], target['timestamp'], rowid, count)).fetchall()
            if name == 'before':
                rows = list(reversed(rows))
            result[name] = [message_dict(row) for row in rows]
    return result


def chat_dict(row, include_last_message):
    result = dict(row)
    result['is_group'] = result['jid'].endswith('@g.us')
    if result.get('last_message_time'):
        result['last_message_time'] = date_value(result['last_message_time'])
    if include_last_message:
        result['last_is_from_me'] = bool(result['last_is_from_me']) if result['last_is_from_me'] is not None else None
    else:
        for key in ('last_message', 'last_sender', 'last_is_from_me'):
            result.pop(key, None)
    return result


CHAT_SELECT = """SELECT c.jid, c.name, m.timestamp AS last_message_time,
    m.content AS last_message, m.sender AS last_sender, m.is_from_me AS last_is_from_me
    FROM chats c LEFT JOIN messages m ON m.rowid = (
        SELECT rowid FROM messages WHERE chat_jid = c.jid
        ORDER BY julianday(timestamp) DESC, rowid DESC LIMIT 1)"""


def list_chats(query=None, limit=20, page=0, include_last_message=True, sort_by='last_active'):
    page_args = pagination(limit, page)
    if sort_by not in ('last_active', 'name'):
        raise ValueError("sort_by must be last_active or name")
    where, args = (' WHERE (c.name LIKE ? OR c.jid LIKE ?)', ['%' + query + '%'] * 2) if query else ('', [])
    order = 'julianday(m.timestamp) DESC, c.jid' if sort_by == 'last_active' else 'c.name, c.jid'
    with database() as conn:
        rows = conn.execute(CHAT_SELECT + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?', [*args, *page_args]).fetchall()
    return [chat_dict(row, include_last_message) for row in rows]


def get_chat(chat_jid, include_last_message=True):
    with database() as conn:
        row = conn.execute(CHAT_SELECT + ' WHERE c.jid = ?', (chat_jid,)).fetchone()
    return chat_dict(row, include_last_message) if row else None


def search_contacts(query):
    with database() as conn:
        rows = conn.execute("""SELECT jid, name FROM chats WHERE jid NOT LIKE '%@g.us'
            AND (name LIKE ? OR jid LIKE ?) ORDER BY name, jid LIMIT 50""", ['%' + query + '%'] * 2).fetchall()
    return [dict(row, phone_number=row['jid'].split('@')[0]) for row in rows]


def get_direct_chat_by_contact(sender_phone_number):
    jid = sender_phone_number if '@' in sender_phone_number else sender_phone_number.lstrip('+') + '@s.whatsapp.net'
    return get_chat(jid)


def get_contact_chats(jid, limit=20, page=0):
    page_args = pagination(limit, page)
    with database() as conn:
        rows = conn.execute(CHAT_SELECT + """ WHERE c.jid = ? OR EXISTS (
            SELECT 1 FROM messages other WHERE other.chat_jid = c.jid AND (other.sender = ? OR other.sender = ?))
            ORDER BY julianday(m.timestamp) DESC, c.jid LIMIT ? OFFSET ?""", [jid, jid, jid.split('@')[0], *page_args]).fetchall()
    return [chat_dict(row, True) for row in rows]


def get_last_interaction(jid):
    with database() as conn:
        row = conn.execute(MESSAGE_SELECT + ' WHERE m.sender = ? OR m.sender = ? OR m.chat_jid = ? ORDER BY ' +
                           MESSAGE_ORDER + ' LIMIT 1', (jid, jid.split('@')[0], jid)).fetchone()
    return message_dict(row) if row else None


def list_pending_replies(before=None, include_groups=False, limit=20, page=0):
    """Candidates only: latest stored message is incoming, not an unread indicator."""
    page_args = pagination(limit, page)
    where, args = ['m.is_from_me = 0'], []
    if not include_groups:
        where.append("c.jid NOT LIKE '%@g.us'")
    if before:
        where.append('julianday(m.timestamp) < julianday(?)')
        args.append(date_value(before))
    with database() as conn:
        rows = conn.execute(CHAT_SELECT.replace('SELECT c.jid', 'SELECT m.id AS message_id, c.jid') +
            ' WHERE ' + ' AND '.join(where) + ' ORDER BY julianday(m.timestamp), c.jid LIMIT ? OFFSET ?',
            [*args, *page_args]).fetchall()
    return [dict(chat_dict(row, True), reason='latest_message_is_incoming') for row in rows]


def get_connection_status():
    result = {'bridge_reachable': False, 'connected': False, 'logged_in': False}
    try:
        response = requests.get(bridge_api_url() + '/status', timeout=5)
        response.raise_for_status()
        data = response.json()
        result.update(bridge_reachable=True, connected=bool(data['connected']), logged_in=bool(data['logged_in']))
        for key in ('state', 'login_required', 'qr_available', 'qr_expires_at', 'next_retry_at', 'message'):
            if key in data:
                result[key] = data[key]
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        result['bridge_error'] = str(exc)
    try:
        with database() as conn:
            row = conn.execute('SELECT COUNT(*) AS count, MAX(julianday(timestamp)) AS latest FROM messages').fetchone()
            latest = conn.execute('SELECT timestamp FROM messages ORDER BY julianday(timestamp) DESC LIMIT 1').fetchone()
        result.update(database_available=True, message_count=row['count'],
                      latest_stored_message_at=date_value(latest[0]) if latest else None)
    except (sqlite3.Error, ValueError) as exc:
        result.update(database_available=False, database_error=str(exc))
    return result


def reply_to_message(chat_jid, message_id, message):
    if not chat_jid or not message_id or not message.strip():
        raise ValueError('chat_jid, message_id and non-empty message are required')
    response = requests.post(bridge_api_url() + '/reply', json={
        'chat_jid': chat_jid, 'message_id': message_id, 'message': message}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return response.json()


def send_message(recipient: str, message: str) -> Tuple[bool, str]:
    try:
        # Validate input
        if not recipient:
            return False, "Recipient must be provided"
        
        url = f"{bridge_api_url()}/send"
        payload = {
            "recipient": recipient,
            "message": message,
        }
        
        response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        
        # Check if the request was successful
        if response.status_code == 200:
            result = response.json()
            return result.get("success", False), result.get("message", "Unknown response")
        else:
            return False, f"Error: HTTP {response.status_code} - {response.text}"
            
    except requests.RequestException as e:
        return False, f"Request error: {str(e)}"
    except json.JSONDecodeError:
        return False, f"Error parsing response: {response.text}"
    except Exception as e:
        return False, f"Unexpected error: {str(e)}"

def send_file(recipient: str, media_path: str) -> Tuple[bool, str]:
    try:
        # Validate input
        if not recipient:
            return False, "Recipient must be provided"
        
        if not media_path:
            return False, "Media path must be provided"
        
        if not os.path.isfile(media_path):
            return False, f"Media file not found: {media_path}"
        
        url = f"{bridge_api_url()}/send"
        payload = {
            "recipient": recipient,
            "media_path": media_path
        }
        
        response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        
        # Check if the request was successful
        if response.status_code == 200:
            result = response.json()
            return result.get("success", False), result.get("message", "Unknown response")
        else:
            return False, f"Error: HTTP {response.status_code} - {response.text}"
            
    except requests.RequestException as e:
        return False, f"Request error: {str(e)}"
    except json.JSONDecodeError:
        return False, f"Error parsing response: {response.text}"
    except Exception as e:
        return False, f"Unexpected error: {str(e)}"

def send_audio_message(recipient: str, media_path: str) -> Tuple[bool, str]:
    try:
        # Validate input
        if not recipient:
            return False, "Recipient must be provided"
        
        if not media_path:
            return False, "Media path must be provided"
        
        if not os.path.isfile(media_path):
            return False, f"Media file not found: {media_path}"

        if not media_path.endswith(".ogg"):
            try:
                media_path = audio.convert_to_opus_ogg_temp(media_path)
            except Exception as e:
                return False, f"Error converting file to opus ogg. You likely need to install ffmpeg: {str(e)}"
        
        url = f"{bridge_api_url()}/send"
        payload = {
            "recipient": recipient,
            "media_path": media_path
        }
        
        response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        
        # Check if the request was successful
        if response.status_code == 200:
            result = response.json()
            return result.get("success", False), result.get("message", "Unknown response")
        else:
            return False, f"Error: HTTP {response.status_code} - {response.text}"
            
    except requests.RequestException as e:
        return False, f"Request error: {str(e)}"
    except json.JSONDecodeError:
        return False, f"Error parsing response: {response.text}"
    except Exception as e:
        return False, f"Unexpected error: {str(e)}"

def download_media(message_id: str, chat_jid: str) -> Optional[str]:
    """Download media from a message and return the local file path.
    
    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message
    
    Returns:
        The local file path if download was successful, None otherwise
    """
    try:
        url = f"{bridge_api_url()}/download"
        payload = {
            "message_id": message_id,
            "chat_jid": chat_jid
        }
        
        response = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        
        if response.status_code == 200:
            result = response.json()
            if result.get("success", False):
                path = result.get("path")
                logger.info("Media downloaded successfully")
                return path
            else:
                logger.warning(f"Download failed: {result.get('message', 'Unknown error')}")
                return None
        else:
            logger.warning(f"Error: HTTP {response.status_code} - {response.text}")
            return None
            
    except requests.RequestException as e:
        logger.warning(f"Request error: {str(e)}")
        return None
    except json.JSONDecodeError:
        logger.warning(f"Error parsing response: {response.text}")
        return None
    except Exception as e:
        logger.warning(f"Unexpected error: {str(e)}")
        return None


def get_authentication_status():
    response = requests.get(bridge_api_url() + '/status', timeout=5)
    response.raise_for_status()
    return response.json()


def get_login_qr():
    response = requests.get(bridge_api_url() + '/login', timeout=5)
    response.raise_for_status()
    return response.json()


def reconnect_whatsapp():
    # Wakes the existing worker. Never logs out a valid session or starts a parallel pairing.
    response = requests.post(bridge_api_url() + '/reconnect', json={}, timeout=5)
    response.raise_for_status()
    return get_login_qr()
