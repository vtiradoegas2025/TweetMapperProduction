"""Durable ownership and narrowly scoped recovery of deployment filter rules."""
import hashlib
import logging
import os
import time
import uuid

from backend_api.services.control_store import db

logger=logging.getLogger(__name__)
BOOT_ID=uuid.uuid4().hex


def _schema(connection):
    connection.execute('CREATE TABLE IF NOT EXISTS stream_rule_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
    connection.execute('''CREATE TABLE IF NOT EXISTS stream_owned_rules(tag TEXT PRIMARY KEY,deployment_id TEXT NOT NULL,
      account_hash TEXT NOT NULL,rule_id TEXT,state TEXT NOT NULL,boot_id TEXT NOT NULL,actor_id TEXT NOT NULL,
      created_at REAL NOT NULL,updated_at REAL NOT NULL,last_error TEXT)''')


def _account(api_key):
    return hashlib.sha256(api_key.encode()).hexdigest()


def _deployment(connection):
    connection.execute('INSERT OR IGNORE INTO stream_rule_meta VALUES(?,?)',('deployment_id',uuid.uuid4().hex))
    return connection.execute("SELECT value FROM stream_rule_meta WHERE key='deployment_id'").fetchone()[0]


def prepare(api_key,context=None):
    """Persist the creation tag before any remote mutation can happen."""
    with db(write=True) as connection:
        _schema(connection)
        deployment=_deployment(connection)
        tag='tweetmapper_'+deployment[:12]+'_'+uuid.uuid4().hex[:20]
        now=time.time()
        connection.execute('INSERT INTO stream_owned_rules VALUES(?,?,?,?,?,?,?,?,?,?)',
                           (tag,deployment,_account(api_key),None,'creating',BOOT_ID,(context or {}).get('actor_id','service:system'),now,now,None))
        return tag


def record_id(tag,rule_id):
    with db(write=True) as connection:
        _schema(connection)
        connection.execute("UPDATE stream_owned_rules SET rule_id=?,state='active',updated_at=? WHERE tag=? AND state<>'deleted'",(rule_id,time.time(),tag))


def cleanup_pending(tag,error=None):
    with db(write=True) as connection:
        _schema(connection)
        connection.execute("UPDATE stream_owned_rules SET state='cleanup_pending',updated_at=?,last_error=? WHERE tag=? AND state<>'deleted'",(time.time(),str(error or '')[:300],tag))


def deleted(tag):
    with db(write=True) as connection:
        _schema(connection)
        connection.execute("UPDATE stream_owned_rules SET state='deleted',updated_at=?,last_error=NULL WHERE tag=?",(time.time(),tag))


def pending(api_key):
    with db(write=True) as connection:
        _schema(connection)
        deployment=_deployment(connection)
        return [dict(row) for row in connection.execute("SELECT * FROM stream_owned_rules WHERE deployment_id=? AND account_hash=? AND state<>'deleted' AND (boot_id<>? OR state='cleanup_pending')",(deployment,_account(api_key),BOOT_ID))]


def status():
    key=os.getenv('TWITTERAPIIO_KEY','')
    with db(write=True) as connection:
        _schema(connection)
        rows=[dict(row) for row in connection.execute("SELECT state,boot_id,account_hash FROM stream_owned_rules WHERE state<>'deleted'")]
    return {'owned_rules':len(rows),
            'recovery_pending':sum(row['account_hash']==_account(key) and (row['boot_id']!=BOOT_ID or row['state']=='cleanup_pending') for row in rows) if key else 0,
            'different_account_pending':sum(row['account_hash']!=_account(key) for row in rows) if key else len(rows)}


def recover(api_key=None):
    """List rules, then delete only exact durable deployment tag/id matches.

    A restore execution hold deliberately requires maintainer reconciliation.
    Never infer ownership from a generic ``tweetmapper_`` prefix alone.
    """
    from backend_api.utils.execution_pause import execution_paused
    if execution_paused():
        return {'held':True,'deleted':0}
    api_key=api_key or os.getenv('TWITTERAPIIO_KEY','')
    if not api_key:
        return {'deleted':0,'pending':0}
    candidates=pending(api_key)
    if not candidates:
        return {'deleted':0,'pending':0}
    from backend_services.twitter_api_io_v2.streaming_client import StreamingClient
    client=StreamingClient(api_key=api_key,query='owned-rule recovery',usage_context={'actor_id':'service:stream-recovery'})
    try:
        body=client._rule_request('GET','get_rules',{},cleanup=True)
        rules=body.get('rules')
        if not isinstance(rules,list) or any(not isinstance(rule,dict) or not rule.get('tag') or not rule.get('rule_id') for rule in rules):
            raise RuntimeError('Provider rule listing did not return rules')
    except Exception as exc:
        logger.error('Owned-rule recovery could not list rules: %s',type(exc).__name__)
        return {'deleted':0,'pending':len(candidates),'error':'Could not verify owned provider rules'}
    removed=0
    for row in candidates:
        matches=[rule for rule in rules if isinstance(rule,dict) and rule.get('tag')==row['tag']
                 and (not row['rule_id'] or str(rule.get('rule_id'))==row['rule_id'])]
        matches=list({str(rule['rule_id']):rule for rule in matches}.values())
        if len(matches)>1:
            cleanup_pending(row['tag'],'Multiple rule IDs share this ownership tag; maintainer reconciliation required')
            continue
        if not matches:
            if row['rule_id']:
                deleted(row['tag'])
                removed+=1
            else:
                # A timed-out creation can still complete remotely after this
                # listing. Do not discard its durable tag or permit a replay.
                cleanup_pending(row['tag'],'Creation outcome unknown; maintainer must confirm absence')
            continue
        for rule in matches:
            record_id(row['tag'],str(rule['rule_id']))
            removed_flag=rule.get('is_delete')
            if removed_flag is True or removed_flag==1 or (isinstance(removed_flag,str) and removed_flag.strip().lower() in ('1','true')):
                deleted(row['tag'])
                removed+=1
                continue
            client._rule_id=str(rule['rule_id'])
            client._owned_rule_tag=row['tag']
            if client._delete_rule():
                removed+=1
    return {'deleted':removed,'pending':len(pending(api_key))}


def acknowledge_absent(tag,*,confirmed=False):
    """Maintainer CLI escape hatch after checking the provider dashboard."""
    if confirmed is not True:
        raise ValueError('Explicit confirmation of provider-side absence is required')
    with db(write=True) as connection:
        _schema(connection)
        changed=connection.execute("UPDATE stream_owned_rules SET state='deleted',updated_at=?,last_error='Maintainer confirmed provider-side absence' WHERE tag=? AND state='cleanup_pending'",(time.time(),tag)).rowcount
    return bool(changed)
