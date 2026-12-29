#!/usr/bin/env python3
"""Live fantasy dashboard feed (12/20/26).

Cloud copy (12/25/26): runs in GitHub Actions from the ld.json snapshot, no board build. Builds doc.json for the "Fantasy live" artifact: this week's matchups, live NFL games,
player stats, Sleeper live points and injury news. Uses FantasyPros + Sleeper projections only
(NOJJW=1), so no Late-Round data goes into the artifact.

  python3 live_feed.py          # live pull; league data rebuilt if over an hour old (~25 s)
  python3 live_feed.py --full   # force the league data rebuild
  python3 live_feed.py --quick  # never rebuild league data
Prints CHANGED or NOCHANGE (nothing new since the last run) as its last line.

A scheduled task then writes feed.json into the artifact's store (db doc live/feed).
"""
import json, os, subprocess, sys, datetime, urllib.request
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
D = HERE
OUTD = HERE
ET = ZoneInfo('America/New_York')


def get(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


HIDE = {'1389362288145747968'}   # leagues kept off the live dash: Up For Debate (Tyler 12/23/26)


def week_now():
    st = get('https://api.sleeper.app/v1/state/nfl')
    return int(st.get('week') or st.get('display_week') or 1)


def scoreboard(week):
    sb = get(f'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?week={week}')
    ab = lambda x: 'WAS' if x == 'WSH' else x
    ev = []
    for e in sb.get('events', []):
        c = e['competitions'][0]; s = e['status']; si = c.get('situation') or {}
        id2 = {cp['team']['id']: ab(cp['team']['abbreviation']) for cp in c['competitors']}
        teams = sorted(({'t': ab(cp['team']['abbreviation']), 'score': cp.get('score'), 'color': cp['team'].get('color'),
                         'home': cp.get('homeAway') == 'home', 'win': bool(cp.get('winner'))} for cp in c['competitors']),
                       key=lambda x: x['home'])
        ev.append({'state': s['type']['state'], 'clock': s.get('displayClock'), 'period': s.get('period'),
                   'detail': s['type'].get('shortDetail'), 'date': e['date'], 'poss': id2.get(si.get('possession')),
                   'rz': bool(si.get('isRedZone')), 'dd': si.get('downDistanceText') or si.get('shortDownDistanceText') or '',
                   'last': ((si.get('lastPlay') or {}).get('text') or '')[:160], 'teams': teams})
    return ev


LINE_KEYS = {'pts_ppr', 'pts_std', 'pass_cmp', 'pass_att', 'pass_yd', 'pass_td', 'pass_int', 'rush_att', 'rush_yd', 'rush_td',
             'rec', 'rec_tgt', 'rec_yd', 'rec_td', 'fgm', 'fga', 'xpm', 'pts_allow', 'sack', 'int', 'fum_rec'}


def stat_keys(ld):
    keys = set(LINE_KEYS)
    for lg in ld['leagues']:
        sc = lg.get('sc') or {}
        for k, v in sc.items():
            if not k.startswith('_'): keys.add(k)
        for grp in ('_lin', '_k', '_def'):
            keys |= set((sc.get(grp) or {}).keys())
        for grp in ('_inc', '_band', '_defband'):
            keys |= {x[0] for x in (sc.get(grp) or [])}
    return keys


def stats(week, ld):
    want = set(ld['players']); keys = stat_keys(ld)
    out = {}
    for x in get(f'https://api.sleeper.com/stats/nfl/2026/{week}?season_type=regular'):
        pid = x.get('player_id')
        if pid in want:
            s = {k: v for k, v in (x.get('stats') or {}).items() if k in keys and v}
            if s: out[pid] = s
    return out


def sleeper_matchups(week, ld):
    out = {}
    for lg in ld['leagues']:
        if lg['plat'] != 'Sleeper': continue
        try:
            M = get(f"https://api.sleeper.app/v1/league/{lg['id']}/matchups/{week}")
        except Exception as ex:
            print('matchups failed', lg['name'], ex); continue
        keep = []
        for m in M:
            need = lg['kind'] == 'chopped' or lg.get('median') or m.get('roster_id') in (lg.get('rid'), lg.get('orid'))
            if not need: continue
            st = [p for p in (m.get('starters') or []) if p != '0']
            pp = m.get('players_points') or {}
            keep.append({'roster_id': m.get('roster_id'), 'matchup_id': m.get('matchup_id'), 'starters': st,
                         'players_points': {p: pp.get(p) for p in st}})
        out[lg['id']] = keep
    return out


TEAMS = {'Arizona Cardinals': 'ARI', 'Atlanta Falcons': 'ATL', 'Baltimore Ravens': 'BAL', 'Buffalo Bills': 'BUF', 'Carolina Panthers': 'CAR',
         'Chicago Bears': 'CHI', 'Cincinnati Bengals': 'CIN', 'Cleveland Browns': 'CLE', 'Dallas Cowboys': 'DAL', 'Denver Broncos': 'DEN',
         'Detroit Lions': 'DET', 'Green Bay Packers': 'GB', 'Houston Texans': 'HOU', 'Indianapolis Colts': 'IND', 'Jacksonville Jaguars': 'JAX',
         'Kansas City Chiefs': 'KC', 'Las Vegas Raiders': 'LV', 'Los Angeles Chargers': 'LAC', 'Los Angeles Rams': 'LAR', 'Miami Dolphins': 'MIA',
         'Minnesota Vikings': 'MIN', 'New England Patriots': 'NE', 'New Orleans Saints': 'NO', 'New York Giants': 'NYG', 'New York Jets': 'NYJ',
         'Philadelphia Eagles': 'PHI', 'Pittsburgh Steelers': 'PIT', 'San Francisco 49ers': 'SF', 'Seattle Seahawks': 'SEA',
         'Tampa Bay Buccaneers': 'TB', 'Tennessee Titans': 'TEN', 'Washington Commanders': 'WAS'}


def injuries(ld):
    """Injury news for every player in the matchups, from the ESPN feed the board keeps (refreshed if stale)."""
    path = os.path.join(D, 'espn_injuries.json')
    try:
        if not os.path.exists(path) or datetime.datetime.now().timestamp() - os.path.getmtime(path) > 1800:
            j = get('https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries')
            json.dump(j, open(path, 'w'))
        j = json.load(open(path))
    except Exception as ex:
        print('injuries failed', ex); return {}
    norm = lambda n: ''.join(ch for ch in n.lower().replace(' jr.', '').replace(' sr.', '').replace(' iii', '').replace(' ii', '') if ch.isalpha())
    by = {}   # (name, team, pos) -> pid; team + position stop look-alikes (12/20: Browns LB Justin Jefferson showed as the MIN WR)
    for pid, p in ld['players'].items():
        if p.get('p') in ('QB', 'RB', 'WR', 'TE', 'K'): by[(norm(p['n']), p.get('t'), p.get('p'))] = pid
    out = {}
    for t in j.get('injuries', []):
        team = TEAMS.get(t.get('displayName', ''))
        for i in t.get('injuries', []):
            a = i.get('athlete') or {}
            pos = (a.get('position') or {}).get('abbreviation', '')
            pos = 'K' if pos == 'PK' else pos
            pid = by.get((norm(a.get('displayName', '')), team, pos))
            if pid and i.get('status') and i.get('status') != 'Active':
                out[pid] = {'s': i['status'], 'c': (i.get('shortComment') or '')[:220], 'd': i.get('date', '')[:10]}
    return out


# ---- exact scores (12/25/26): leagues whose own site gives live points without a login -------------------
MFL_T = {'NOS': 'NO', 'GBP': 'GB', 'KCC': 'KC', 'LVR': 'LV', 'NEP': 'NE', 'SFO': 'SF', 'TBB': 'TB', 'JAC': 'JAX', 'HST': 'HOU',
         'BLT': 'BAL', 'CLV': 'CLE', 'ARZ': 'ARI', 'RAM': 'LAR'}
ESPN_T = {1: 'ATL', 2: 'BUF', 3: 'CHI', 4: 'CIN', 5: 'CLE', 6: 'DAL', 7: 'DEN', 8: 'DET', 9: 'GB', 10: 'TEN', 11: 'IND', 12: 'KC', 13: 'LV',
          14: 'LAR', 15: 'MIA', 16: 'MIN', 17: 'NE', 18: 'NO', 19: 'NYG', 20: 'NYJ', 21: 'PHI', 22: 'ARI', 23: 'PIT', 24: 'LAC', 25: 'SF',
          26: 'SEA', 27: 'TB', 28: 'WAS', 29: 'CAR', 30: 'JAX', 33: 'BAL', 34: 'HOU'}
ESPN_P = {1: 'QB', 2: 'RB', 3: 'WR', 4: 'TE', 5: 'K', 16: 'DEF'}
ESPN_PUBLIC = {'1028390992': 2}     # league id -> my team id; only leagues ESPN serves without a login
MFL_ME = {'66453': '0005'}


def _norm(n):
    n = n.lower()
    for x in (' jr.', ' sr.', ' jr', ' sr', ' iii', ' ii', ' iv'): n = n.replace(x, '')
    return ''.join(ch for ch in n if ch.isalpha())


def _resolver(ld):
    idx = {(_norm(p['n']), p.get('p')): pid for pid, p in ld['players'].items() if p.get('p') != 'DEF'}
    def res(name, pos, team, tag):
        if pos == 'DEF':
            ld['players'].setdefault(team, {'n': team, 'p': 'DEF', 't': team}); return team
        pid = idx.get((_norm(name), pos))
        if pid is None:
            pid = tag; ld['players'][pid] = {'n': name, 'p': pos, 't': team}
        return pid
    return res


def exact(week, ld):
    """{league id: {'me': [[pid, pts], ...], 'op': [...]}} with the site's own live points and current starters."""
    out = {}; res = _resolver(ld)
    ids = {str(lg['id']): lg for lg in ld['leagues']}
    for lid, fid in MFL_ME.items():
        if lid not in ids: continue
        try:
            L = get(f'https://www42.myfantasyleague.com/2026/export?TYPE=liveScoring&L={lid}&W={week}&DETAILS=1&JSON=1')['liveScoring']
            ms = L.get('matchup') or []; ms = ms if isinstance(ms, list) else [ms]
            m = next(x for x in ms if any(f['id'] == fid for f in x['franchise']))
            st = {f['id']: [p for p in f['players']['player'] if p.get('status') == 'starter'] for f in m['franchise']}
            want = ','.join(p['id'] for l in st.values() for p in l)
            P = get(f'https://api.myfantasyleague.com/2026/export?TYPE=players&PLAYERS={want}&JSON=1')['players']['player']
            P = {p['id']: p for p in (P if isinstance(P, list) else [P])}
            def side(l):
                r = []
                for p in l:
                    q = P.get(p['id']) or {}; last, _, first = (q.get('name') or '').partition(', ')
                    pos = {'PK': 'K', 'Def': 'DEF'}.get(q.get('position'), q.get('position')); tm = MFL_T.get(q.get('team'), q.get('team'))
                    r.append([res((first + ' ' + last).strip(), pos, tm, 'mfl' + p['id']), float(p.get('score') or 0)])
                return r
            opp = next(k for k in st if k != fid)
            out[lid] = {'me': side(st[fid]), 'op': side(st[opp])}
        except Exception as ex:
            print('exact MFL failed', lid, ex)
    for lid, tid in ESPN_PUBLIC.items():
        if lid not in ids: continue
        try:
            j = get(f'https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/2026/segments/0/leagues/{lid}'
                    f'?view=mMatchup&view=mMatchupScore&scoringPeriodId={week}')
            mp = (j.get('status') or {}).get('currentMatchupPeriod')
            m = next(x for x in j['schedule'] if x.get('matchupPeriodId') == mp and tid in (x['home']['teamId'], (x.get('away') or {}).get('teamId')))
            def side(t):
                r = []
                for e in sorted(t['rosterForCurrentScoringPeriod']['entries'], key=lambda e: e['lineupSlotId']):
                    if e['lineupSlotId'] in (20, 21): continue
                    pe = e['playerPoolEntry']; pl = pe['player']; pos = ESPN_P.get(pl.get('defaultPositionId')); tm = ESPN_T.get(pl.get('proTeamId'))
                    if not pos: continue
                    r.append([res(pl['fullName'], pos, tm, 'espn' + str(pl['id'])), round(float(pe.get('appliedStatTotal') or 0), 2)])
                return r
            me, op = (m['home'], m['away']) if m['home']['teamId'] == tid else (m['away'], m['home'])
            out[lid] = {'me': side(me), 'op': side(op)}
        except Exception as ex:
            print('exact ESPN failed', lid, ex)
    return out



# Tonight tab (12/28/26): players it needs that the lineup snapshot leaves out, and ECFFL's other semifinal
EXTRA = {'8148': {'n': 'Jameson Williams', 'p': 'WR', 't': 'DET'}, '10905': {'n': 'Brian Branch', 'p': 'DB', 't': 'DET'},
         '13377': {'n': 'Arvell Reese', 'p': 'LB', 't': 'NYG'}}
EXTRA_PROJ = {'1389389748744753152': {'10905': 7.5, '13377': 18.1}}
SEMI = {'66453': ('0012', '0010')}


def semis(week):
    out = {}
    for lid, fids in SEMI.items():
        try:
            L = get(f'https://www42.myfantasyleague.com/2026/export?TYPE=liveScoring&L={lid}&W={week}&JSON=1')['liveScoring']
            out[lid] = {f['id']: float(f.get('score') or 0) for m in L['matchup'] for f in m['franchise'] if f['id'] in fids}
        except Exception as ex:
            print('semis failed', lid, ex)
    return out


def main():
    import hashlib
    ld = json.load(open(os.path.join(HERE, 'ld.json')))   # league snapshot (lineups, scoring, projections) pushed from the Mac
    week = ld['week']
    ld['leagues'] = [lg for lg in ld['leagues'] if str(lg['id']) not in HIDE]
    ld['proj'] = {k: v for k, v in ld.get('proj', {}).items() if str(k) not in HIDE}
    if week == 16:
        for k, v in EXTRA.items(): ld['players'].setdefault(k, v)
        for lid, pr in EXTRA_PROJ.items():
            for k, v in pr.items(): ld['proj'].setdefault(lid, {}).setdefault(k, v)
    feed = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'), 'week': week, 'ld': ld,
            'events': scoreboard(week), 'stats': stats(week, ld), 'sm': sleeper_matchups(week, ld), 'inj': injuries(ld)}
    feed['ex'] = exact(week, ld)   # may add players to ld, so it runs before the hash
    if week == 16: feed['semi'] = semis(week)
    body = {k: v for k, v in feed.items() if k != 'at'}
    h = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:16]
    old = None
    try: old = json.load(open(os.path.join(HERE, 'meta.json')))
    except Exception: pass
    s = json.dumps({'feed': feed}, separators=(',', ':'))
    if len(s) > 250_000:
        raise SystemExit('feed too big for one store document (256 KB)')
    if old and old.get('h') == h:
        print('NOCHANGE'); return
    open(os.path.join(HERE, 'doc.json'), 'w').write(s)
    json.dump({'h': h, 'at': feed['at']}, open(os.path.join(HERE, 'meta.json'), 'w'))
    print(f"doc.json {len(s)//1024} KB, week {week}, {len(feed['stats'])} players with stats")
    print('CHANGED')


if __name__ == '__main__':
    main()
