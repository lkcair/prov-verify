"""Gold: the dependency graph of every run, one PostgreSQL database per site, Neo4j beside it.

A vertex is a PROV entity or activity; an edge u -> v says u depends on v (prov:used, prov:wasGeneratedBy,
prov:wasDerivedFrom, prov:wasInformedBy, and rdfs:seeAlso to the document a source names, which several runs share).
Each run lives on one site, chosen on a hash ring, as in PROV-DIST; a document vertex lives on every site that has a run
reading it, so an impact query goes to those sites only.

Every site keeps three forms of the same graph, each maintained as silver facts arrive, in any order:
  adjacency   the edges, indexed at both ends; an audit is a recursive query
  closure     every (u, v) with u depending on v; an audit is one probe
  labels      a 2-hop reachability index (pruned landmark labelling), kept correct under insertion by a resumed pruned
              search from the new edge; an audit is one join of u's out-labels with v's in-labels
and Neo4j holds the edges once more, for its own traversal. A retracted edge rebuilds its run's closure and labels.
"""

import bisect
import hashlib
import logging
import os
import time
from collections import defaultdict

import threading

import psycopg2

from provvoc.config import PROV
from rdflib import RDFS

logger = logging.getLogger(__name__)

DEP = {str(PROV.used), str(PROV.wasGeneratedBy), str(PROV.wasDerivedFrom), str(PROV.wasInformedBy), str(RDFS.seeAlso)}
DEP_ANY = PROV.wasDerivedFrom   # resync only needs the edge, not which relation stated it
SITES = int(os.environ.get("PROVDIST_SITES", "2"))
DSN = os.environ.get("PROVDIST_PG_DSN", "host=labterminal-lab-pg port=5432 user=provdist dbname=postgres")
NEO4J_URI = os.environ.get("NEO4J_URI", "bolt://labterminal-lab-neo4j:7687")
# not NEO4J_PASSWORD: the Neo4j image reads every NEO4J_* variable of the shared env file as a setting
NEO4J_AUTH = ("neo4j", os.environ.get("PROVDIST_NEO4J_PASSWORD", ""))
SCHEMA = """
CREATE TABLE IF NOT EXISTS vertex (id BIGSERIAL PRIMARY KEY, iri TEXT UNIQUE NOT NULL, run TEXT, shared BOOLEAN DEFAULT false);
CREATE TABLE IF NOT EXISTS adjacency (u BIGINT NOT NULL, v BIGINT NOT NULL, run TEXT NOT NULL, PRIMARY KEY (u, v));
CREATE INDEX IF NOT EXISTS adjacency_v ON adjacency (v);
CREATE TABLE IF NOT EXISTS closure (u BIGINT NOT NULL, v BIGINT NOT NULL, PRIMARY KEY (u, v));
CREATE INDEX IF NOT EXISTS closure_v ON closure (v);
CREATE TABLE IF NOT EXISTS lab_out (x BIGINT NOT NULL, hub BIGINT NOT NULL, PRIMARY KEY (x, hub));
CREATE TABLE IF NOT EXISTS lab_in (x BIGINT NOT NULL, hub BIGINT NOT NULL, PRIMARY KEY (x, hub));
CREATE INDEX IF NOT EXISTS lab_in_hub ON lab_in (hub);
"""


def ring_hash(text):
    return int(hashlib.sha1(text.encode("utf-8")).hexdigest()[:12], 16)


class Ring:
    """Consistent hashing with virtual nodes: adding a site moves only the runs that now hash to it."""

    def __init__(self, sites, vnodes=64):
        self.points = sorted((ring_hash(f"site{s}#{i}"), s) for s in range(sites) for i in range(vnodes))
        self.keys = [p for p, _ in self.points]

    def site(self, run):
        i = bisect.bisect(self.keys, ring_hash(run)) % len(self.points)
        return self.points[i][1]


def _admin():
    con = psycopg2.connect(DSN)
    con.autocommit = True
    return con


def ensure_site(n):
    name = f"provdist_site{n}"
    admin = _admin()
    try:
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
            if not cur.fetchone():
                cur.execute(f"CREATE DATABASE {name}")
    finally:
        admin.close()
    dsn = " ".join(kv for kv in DSN.split() if not kv.startswith("dbname="))
    con = psycopg2.connect(f"{dsn} dbname={name}")
    with con.cursor() as cur:
        cur.execute(SCHEMA)
    con.commit()
    return con


class Site:
    """One site's database, with the out and in neighbours and labels mirrored in memory for the label search."""

    def __init__(self, n):
        self.n = n
        # the writer: only the consumer uses it, under the service lock; readers never touch its transaction
        self.con = ensure_site(n)
        base = " ".join(kv for kv in DSN.split() if not kv.startswith("dbname="))
        self.dsn = f"{base} dbname=provdist_site{n}"
        self._local = threading.local()
        self.ids, self.out, self.inn = {}, defaultdict(set), defaultdict(set)
        self.lout, self.lin = defaultdict(set), defaultdict(set)
        with self.con.cursor() as cur:
            cur.execute("SELECT id, iri FROM vertex")
            self.ids = {iri: i for i, iri in cur.fetchall()}
            cur.execute("SELECT u, v FROM adjacency")
            for u, v in cur.fetchall():
                self.out[u].add(v)
                self.inn[v].add(u)
            cur.execute("SELECT x, hub FROM lab_out")
            for x, h in cur.fetchall():
                self.lout[x].add(h)
            cur.execute("SELECT x, hub FROM lab_in")
            for x, h in cur.fetchall():
                self.lin[x].add(h)

    def reader(self):
        """A read connection for the calling thread, in autocommit, so a read never ends the writer's transaction."""
        c = getattr(self._local, "con", None)
        if c is None or c.closed:
            c = psycopg2.connect(self.dsn)
            c.autocommit = True
            self._local.con = c
        return c

    def vertex(self, cur, iri, run, shared):
        if iri in self.ids:
            return self.ids[iri]
        cur.execute("INSERT INTO vertex (iri, run, shared) VALUES (%s, %s, %s) ON CONFLICT (iri) DO UPDATE SET iri = "
                    "EXCLUDED.iri RETURNING id", (iri, None if shared else run, shared))
        i = cur.fetchone()[0]
        self.ids[iri] = i
        # every vertex is its own hub
        self.lout[i].add(i)
        self.lin[i].add(i)
        cur.execute("INSERT INTO lab_out VALUES (%s, %s), (%s, %s) ON CONFLICT DO NOTHING", (i, i, i, i))
        cur.execute("INSERT INTO lab_in VALUES (%s, %s) ON CONFLICT DO NOTHING", (i, i))
        return i

    def reach(self, a, b):
        return bool(self.lout[a] & self.lin[b])

    def insert(self, cur, u, v, run):
        if v in self.out[u]:
            return False
        self.out[u].add(v)
        self.inn[v].add(u)
        cur.execute("INSERT INTO adjacency VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (u, v, run))
        # closure: everything that reaches u now reaches everything v reaches
        cur.execute("""INSERT INTO closure (u, v)
                       SELECT a.x, b.y FROM (SELECT %s::bigint AS x UNION SELECT u FROM closure WHERE v = %s) a
                       CROSS JOIN (SELECT %s::bigint AS y UNION SELECT v FROM closure WHERE u = %s) b
                       ON CONFLICT DO NOTHING""", (u, u, v, v))
        # labels: resume a pruned search from the new edge for every hub that reaches u, and back from u for every
        # hub v reaches
        new_in, new_out = [], []
        for h in list(self.lin[u]):
            stack, seen = [v], set()
            while stack:
                w = stack.pop()
                if w in seen:
                    continue
                seen.add(w)
                if self.reach(h, w):
                    continue
                self.lin[w].add(h)
                new_in.append((w, h))
                stack.extend(self.out[w])
        for h in list(self.lout[v]):
            stack, seen = [u], set()
            while stack:
                w = stack.pop()
                if w in seen:
                    continue
                seen.add(w)
                if self.reach(w, h):
                    continue
                self.lout[w].add(h)
                new_out.append((w, h))
                stack.extend(self.inn[w])
        if new_in:
            cur.executemany("INSERT INTO lab_in VALUES (%s, %s) ON CONFLICT DO NOTHING", new_in)
        if new_out:
            cur.executemany("INSERT INTO lab_out VALUES (%s, %s) ON CONFLICT DO NOTHING", new_out)
        return True

    def rebuild_part(self, cur, seeds, targets=()):
        """After retracted edges: closure and labels again for the part of the site they can change.

        The part is every vertex linked to a retracted edge's source through vertices that have edges of their own. A
        vertex with no outgoing edge (a shared source that many runs read) reaches nothing, so the search stops there
        and only its incoming edges and labels from the part are redone. Nothing outside the part can reach into it,
        since every edge into the part starts inside it, so the closure rows and labels of the rest of the site stay."""
        part, sinks, stack = set(), set(), [s for s in seeds if s is not None]
        # a retracted edge's target may now be cut off from its source, and still holds the source's hubs
        for t in targets:
            if self.out[t]:
                stack.append(t)
            else:
                sinks.add(t)
        while stack:
            w = stack.pop()
            if w in part:
                continue
            part.add(w)
            for x in self.out[w] | self.inn[w]:
                if x in part:
                    continue
                if self.out[x]:
                    stack.append(x)
                else:
                    sinks.add(x)
        if not part:
            return 0
        sinks -= part
        ids = list(part)
        cur.execute("SELECT u, v, run FROM adjacency WHERE u = ANY(%s)", (ids,))
        edges = cur.fetchall()
        cur.execute("DELETE FROM adjacency WHERE u = ANY(%s)", (ids,))
        cur.execute("DELETE FROM closure WHERE u = ANY(%s)", (ids,))
        cur.execute("DELETE FROM lab_out WHERE x = ANY(%s)", (ids,))
        cur.execute("DELETE FROM lab_in WHERE x = ANY(%s) OR (x = ANY(%s) AND hub = ANY(%s))", (ids, list(sinks), ids))
        for w in part:
            self.out[w], self.inn[w] = set(), set()
            self.lout[w], self.lin[w] = {w}, {w}
        for x in sinks:
            self.inn[x] -= part
            self.lin[x] -= part
        cur.executemany("INSERT INTO lab_out VALUES (%s, %s) ON CONFLICT DO NOTHING", [(w, w) for w in ids])
        cur.executemany("INSERT INTO lab_in VALUES (%s, %s) ON CONFLICT DO NOTHING", [(w, w) for w in ids])
        for u, v, run in edges:
            self.insert(cur, u, v, run)
        return len(edges)

    def rebuild(self, cur):
        """The whole site's closure and labels again from the adjacency (the rebuild endpoint and recovery)."""
        cur.execute("TRUNCATE closure, lab_out, lab_in")
        self.out, self.inn = defaultdict(set), defaultdict(set)
        self.lout, self.lin = defaultdict(set), defaultdict(set)
        for i in self.ids.values():
            self.lout[i].add(i)
            self.lin[i].add(i)
        selves = [(i, i) for i in sorted(set(self.ids.values()))]
        cur.executemany("INSERT INTO lab_out VALUES (%s, %s) ON CONFLICT DO NOTHING", selves)
        cur.executemany("INSERT INTO lab_in VALUES (%s, %s) ON CONFLICT DO NOTHING", selves)
        cur.execute("CREATE TEMP TABLE IF NOT EXISTS keep (u BIGINT, v BIGINT, run TEXT)")
        cur.execute("TRUNCATE keep")
        cur.execute("INSERT INTO keep SELECT * FROM adjacency")
        cur.execute("TRUNCATE adjacency")
        cur.execute("SELECT u, v, run FROM keep")
        for u, v, run in cur.fetchall():
            self.insert(cur, u, v, run)


class Gold:
    def __init__(self):
        self.ring = Ring(SITES)
        self.sites = {n: Site(n) for n in range(SITES)}
        self._neo, self._neo_tried = None, 0.0

    @property
    def neo(self):
        """The Neo4j driver, connected on first use and retried every 30 s while Neo4j is starting or down."""
        if self._neo is not None or not NEO4J_AUTH[1] or time.time() - self._neo_tried < 30:
            return self._neo
        self._neo_tried = time.time()
        try:
            from neo4j import GraphDatabase
            driver = GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH, notifications_min_severity="OFF")
            with driver.session() as s:
                s.run("CREATE CONSTRAINT v_iri IF NOT EXISTS FOR (v:V) REQUIRE v.iri IS UNIQUE")
            self._neo = driver
            logger.info("neo4j connected")
        except Exception as exc:
            logger.error("neo4j unavailable, gold continues without it: %s", exc)
        return self._neo

    def site_of(self, run):
        return self.ring.site(run)

    def apply(self, run, changes):
        """changes: [(op, s, p, o)] with n3 or plain strings for IRIs; applies the dependency edges among them. A
        failure rolls the site back, reloads its mirror from the database, and tries once more."""
        edges = [(op, s, o) for op, s, p, o in changes if p in DEP and o.startswith("http")]
        if not edges:
            return {"inserted": 0, "retracted": 0}
        n = self.site_of(run)
        try:
            return self._apply(run, edges)
        except Exception as exc:
            logger.error("gold write for %s failed on site %d, retrying after a reload: %s", run, n, exc, exc_info=True)
            self.reset(n)
            return self._apply(run, edges)

    def reset(self, n):
        """Drop the site's connection (and any failed transaction) and load its mirror again from PostgreSQL."""
        try:
            self.sites[n].con.rollback()
            self.sites[n].con.close()
        except Exception:
            pass
        self.sites[n] = Site(n)

    def clear(self):
        """Empty every site and Neo4j; gold is then rebuilt from silver (it is derived data)."""
        for n, site in list(self.sites.items()):
            for attempt in range(5):
                try:
                    with site.con.cursor() as cur:
                        # a reader mid-query holds a share lock; wait briefly for it instead of deadlocking
                        cur.execute("SET lock_timeout = '5s'")
                        cur.execute("TRUNCATE vertex, adjacency, closure, lab_out, lab_in RESTART IDENTITY")
                    site.con.commit()
                    break
                except psycopg2.Error as exc:
                    site.con.rollback()
                    logger.warning("clearing site %d, attempt %d: %s", n, attempt + 1, exc)
                    time.sleep(1)
            else:
                raise RuntimeError(f"site {n} could not be cleared")
            self.reset(n)
        if self.neo:
            with self.neo.session() as s:
                s.run("MATCH (n) DETACH DELETE n")

    def integrity(self):
        """Every edge names stored vertices, and the closure holds every edge (a closure without its edge is a defect)."""
        out = {}
        for n, site in self.sites.items():
            with site.reader().cursor() as cur:
                cur.execute("SELECT count(*) FROM adjacency a WHERE NOT EXISTS (SELECT 1 FROM vertex x WHERE x.id = a.u) "
                            "OR NOT EXISTS (SELECT 1 FROM vertex x WHERE x.id = a.v)")
                orphans = cur.fetchone()[0]
                cur.execute("SELECT count(*) FROM adjacency a WHERE NOT EXISTS "
                            "(SELECT 1 FROM closure c WHERE c.u = a.u AND c.v = a.v)")
                unclosed = cur.fetchone()[0]
                out[f"site{n}"] = {"orphan_edges": orphans, "edges_missing_from_closure": unclosed}
        return out

    def resync(self, run, facts):
        """Make the run's gold edges equal the dependency edges among its current silver facts: insert what is
        missing, remove what silver no longer states. Repairs a run whose gold writes failed."""
        want = {(s, o) for s, p, o in facts if p in DEP and o.startswith("http")}
        site = self.sites[self.site_of(run)]
        name = {i: iri for iri, i in site.ids.items()}
        with site.reader().cursor() as cur:
            cur.execute("SELECT u, v FROM adjacency WHERE run = %s", (run,))
            have = {(name.get(u), name.get(v)) for u, v in cur.fetchall()}
        changes = [("assert", s, str(DEP_ANY), o) for s, o in want - have] + \
                  [("retract", s, str(DEP_ANY), o) for s, o in have - want if s and o]
        out = self.apply(run, changes) if changes else {"inserted": 0, "retracted": 0}
        return {**out, "missing": len(want - have), "extra": len(have - want)}

    def _apply(self, run, edges):
        site = self.sites[self.site_of(run)]
        inserted, retracted, neo_rows, seeds, targets = 0, 0, [], set(), set()
        t0 = time.perf_counter()
        with site.con.cursor() as cur:
            for op, s, o in edges:
                shared = not o.startswith("https://w3id.org/prov-voc/run/")
                u = site.vertex(cur, s, run, False)
                v = site.vertex(cur, o, run, shared)
                if op == "assert":
                    if site.insert(cur, u, v, run):
                        inserted += 1
                        neo_rows.append({"u": s, "v": o, "run": run, "shared": shared})
                elif v in site.out[u]:
                    site.out[u].discard(v)
                    site.inn[v].discard(u)
                    cur.execute("DELETE FROM adjacency WHERE u = %s AND v = %s", (u, v))
                    retracted += 1
                    seeds.add(u)
                    targets.add(v)
            if retracted:
                redone = site.rebuild_part(cur, seeds, targets)
                logger.info("gold site %s: %d retracted edges, %d edges of their part redone", site.n, retracted, redone)
        site.con.commit()
        pg_s = time.perf_counter() - t0
        if self.neo and neo_rows:
            try:
                with self.neo.session() as s:
                    s.run("UNWIND $rows AS r MERGE (a:V {iri: r.u}) ON CREATE SET a.run = r.run "
                          "MERGE (b:V {iri: r.v}) ON CREATE SET b.run = CASE WHEN r.shared THEN null ELSE r.run END "
                          "MERGE (a)-[:DEP]->(b)", rows=neo_rows)
            except Exception as exc:
                logger.error("neo4j write failed: %s", exc)
        return {"inserted": inserted, "retracted": retracted, "site": site.n, "pg_s": round(pg_s, 4)}

    # queries -----------------------------------------------------------------------------------------------
    def _ids(self, site, *iris):
        return [site.ids.get(i) for i in iris]

    def audit(self, run, u_iri, v_iri, silver=None):
        """Does u depend on v? Every gold form answers, each timed the same way; they must agree."""
        site = self.sites[self.site_of(run)]
        u, v = self._ids(site, u_iri, v_iri)
        out = {"site": site.n, "arms": {}}
        if u is None or v is None:
            out["answer"] = False
            return out
        arms = {
            "graph": ("WITH RECURSIVE up(x) AS (SELECT %s::bigint UNION SELECT a.v FROM adjacency a JOIN up ON a.u = up.x) "
                      "SELECT EXISTS (SELECT 1 FROM up WHERE x = %s)", (u, v)),
            "closure": ("SELECT EXISTS (SELECT 1 FROM closure WHERE u = %s AND v = %s)", (u, v)),
            "index": ("SELECT EXISTS (SELECT 1 FROM lab_out o JOIN lab_in i ON o.hub = i.hub WHERE o.x = %s AND i.x = %s)",
                      (u, v)),
        }
        with site.reader().cursor() as cur:
            for name, (sql, args) in arms.items():
                best, ans = None, None
                for _ in range(3):
                    t0 = time.perf_counter()
                    cur.execute(sql, args)
                    ans = cur.fetchone()[0]
                    dt = time.perf_counter() - t0
                    best = dt if best is None else min(best, dt)
                out["arms"][name] = {"answer": bool(ans), "ms": round(best * 1000, 3)}
        if self.neo:
            try:
                best, ans = None, None
                with self.neo.session() as s:
                    for _ in range(3):
                        t0 = time.perf_counter()
                        ans = s.run("MATCH (a:V {iri: $u}), (b:V {iri: $v}) RETURN EXISTS { (a)-[:DEP*]->(b) } AS r",
                                    u=u_iri, v=v_iri).single()["r"]
                        dt = time.perf_counter() - t0
                        best = dt if best is None else min(best, dt)
                out["arms"]["neo4j"] = {"answer": bool(ans), "ms": round(best * 1000, 3)}
            except Exception as exc:
                out["arms"]["neo4j"] = {"error": str(exc)[:200]}
        if silver is not None:
            out["arms"]["silver"] = silver(run, u_iri, v_iri)
        answers = {a["answer"] for a in out["arms"].values() if "answer" in a}
        out["answer"] = answers.pop() if len(answers) == 1 else None
        out["agree"] = len({a["answer"] for a in out["arms"].values() if "answer" in a}) <= 1
        return out

    def ancestors(self, run, iri):
        """Everything iri depends on, from the closure of its run's site."""
        site = self.sites[self.site_of(run)]
        i = site.ids.get(iri)
        if i is None:
            return []
        with site.reader().cursor() as cur:
            cur.execute("SELECT x.iri FROM closure c JOIN vertex x ON x.id = c.v WHERE c.u = %s", (i,))
            rows = [r[0] for r in cur.fetchall()]
        return rows

    def impact(self, iri):
        """Everything that depends on iri, on every site that holds it (a shared document is on several)."""
        found, sites = set(), []
        for n, site in self.sites.items():
            i = site.ids.get(iri)
            if i is None:
                continue
            sites.append(n)
            with site.reader().cursor() as cur:
                cur.execute("SELECT x.iri, x.run FROM closure c JOIN vertex x ON x.id = c.u WHERE c.v = %s", (i,))
                found |= set(cur.fetchall())
            return {"sites": sites, "dependents": sorted(found)}

    def stats(self):
        out = {}
        for n, site in self.sites.items():
            with site.reader().cursor() as cur:
                cur.execute("SELECT (SELECT count(*) FROM vertex), (SELECT count(*) FROM adjacency), "
                            "(SELECT count(*) FROM closure), (SELECT count(*) FROM lab_out) + (SELECT count(*) FROM lab_in), "
                            "pg_database_size(current_database())")
                vtx, adj, clo, labels, size = cur.fetchone()
                out[f"site{n}"] = {"vertices": vtx, "edges": adj, "closure_rows": clo, "label_rows": labels, "bytes": size}
        if self.neo:
            try:
                with self.neo.session() as s:
                    n = s.run("MATCH (v:V) RETURN count(v) AS n").single()["n"]
                    m = s.run("MATCH ()-[e:DEP]->() RETURN count(e) AS m").single()["m"]
                    out["neo4j"] = {"vertices": n, "edges": m}
            except Exception as exc:
                out["neo4j"] = {"error": str(exc)[:200]}
        return out
