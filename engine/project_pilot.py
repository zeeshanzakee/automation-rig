"""Fixed CSV pilot contract and independent outcome oracle (no effects).

David can freeze this plan before any project-native authorisation. Results
from this module are proposals only, never an approval or execution receipt.
Actual native isolation, registered execution provenance and Git identity
must be verified by the trusted runtime before accepting any evidence.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import re

from engine.commissioned_inputs import digest

SCOPE = ('src/csv_core.py', 'src/csv_report.py')
STAGES = (
    ('plan', 'delivery'), ('implement', 'development'),
    ('candidate_test', 'testing'), ('candidate_review', 'quality'),
    ('integrate', 'release'), ('integration_test', 'testing'),
    ('acceptance', 'quality'), ('release_candidate', 'release'),
)

# Independently maintained synthetic fixtures; not editable by Idris.
@dataclass(frozen=True)
class Case:
    id: str
    csv: str
    expected: tuple[tuple[str, str], ...] | None = None
    diagnostic: tuple[str, ...] = ()

CASES = (
    Case('sample', 'category,amount\nbooks,12.50\nfood,8.00\nbooks,7.50\n', (('books','20.00'),('food','8.00'))),
    Case('decimal', 'category,amount\na,0.10\na,0.20\n', (('a','0.30'),)),
    Case('negative', 'category,amount\na,3.00\na,-4.25\n', (('a','-1.25'),)),
    Case('duplicate', 'category,amount\na,1.00\na,1.00\n', (('a','2.00'),)),
    Case('order_trim_case', 'category,amount\nz,1\n a ,2\nA,3\na,4\n', (('A','3.00'),('a','6.00'),('z','1.00'))),
    Case('short_row', 'category,amount\na,1\nb\n', diagnostic=('3',)),
    Case('extra_column','category,amount\na,1,extra\n', diagnostic=('2',)),
    Case('missing_category','category,amount\n,1\n', diagnostic=('2','category')),
    Case('blank_category','category,amount\n   ,1\n', diagnostic=('2','category')),
    Case('precision','category,amount\na,1.001\n', diagnostic=('2','amount')),
    Case('missing_column','category,total\na,1\n', diagnostic=('amount',)),
    Case('invalid_amount','category,amount\na,1\nb,invalid\n', diagnostic=('3','amount','invalid')),
    Case('nonfinite_amount','category,amount\na,NaN\n', diagnostic=('2','amount')),
    Case('invalid_quoting','category,amount\n"a,1\n', diagnostic=('2',)),
)

# The owner must approve this concrete representation with the goal. It is
# not silently asserted to be specified by the existing ADR.
INTERFACE = {
    'core': 'aggregate(csv_text: str) -> list[dict]; raises ValueError on invalid input',
    'cli': 'python -B src/csv_report.py INPUT.csv',
    'stdout': 'JSON array of objects with exactly category, amount (decimal string), currency (AUD)',
    'invalid_input': 'nonzero exit; empty stdout; actionable stderr',
    'dependencies': 'Python standard library only',
}


def test_plan(*, legacy=False, extended=False):
    """Canonical synthetic test plan; independent of candidate code."""
    rows = [{'id': c.id, 'csv': c.csv, 'expected': (
        [{'category': name, 'amount': amount, 'currency': 'AUD'} for name, amount in c.expected]
        if c.expected is not None else None), 'diagnostic': list(c.diagnostic)} for c in suite_cases(extended)]
    if not legacy:
        for row in rows:
            if row["id"]=="combined":
                row["diagnostic_rule"]="Row or line 2, amount and a numeric validation reason on the same line"
            if row["id"]=="invalid_amount":
                row["diagnostic_alternatives"]={"invalid":["invalid","expected a decimal number"]}
    return rows


def preview(package, requirements_revision, architecture_revision, backlog_revision, *, legacy=False):
    """Freeze only the exact two-component showcase package as a proposal."""
    revisions = {'requirements': requirements_revision, 'architecture': architecture_revision,
                 'backlog': backlog_revision}
    if any(not isinstance(v, str) or not re.fullmatch(r'[a-f0-9]{64}', v) for v in revisions.values()):
        raise ValueError('invalid_revision')
    children = {r['id']: r for r in package['subtasks']}
    if (package['id'] != 'PRJ-001' or package['status'] != 'proposed'
            or package.get('dispatchable') is not False
            or len(package['subtasks']) != 2 or set(children) != {'PRJ-001.1','PRJ-001.2'}):
        raise ValueError('unexpected_package')
    cli, core = children['PRJ-001.1'], children['PRJ-001.2']
    for row, component, deps in ((core,'CMP-CORE',[]),(cli,'CMP-CLI',['PRJ-001.2'])):
        if (row['status'] != 'proposed' or row.get('dispatchable') is not False
                or row.get('parent_id') != 'PRJ-001' or row.get('dependencies') != deps
                or set(row.get('requirement_refs',[])) != {'REQ-001','REQ-002'}
                or set(row.get('architecture_refs',[])) != {'ADR-CSV-001',component}):
            raise ValueError('unexpected_component')
    body = {'workspace_id':'showcase-csv', 'task_id':'PRJ-001', 'revisions': revisions,
            'package_sha256':digest(package), 'interface':deepcopy(INTERFACE),
            'edit_scope':list(SCOPE), 'test_plan_sha256':digest(test_plan(legacy=legacy)),
            'test_ids':[case.id for case in CASES], 'stages': [dict(stage=s, principal=p) for s,p in STAGES],
            'max_duration_seconds':172800, 'production_promotion':False,
            'native_acceptance':'pending', 'dispatch_authorised':False}
    return {**body,'proposal_sha256':digest(body)}


def assess_case(case_id, *, exit_code, stdout, stderr, input_before, input_after, extended=False):
    """Host-side oracle over a process observation, not proof of its origin.

    The calling Noah runtime must supply observations from an actual sandboxed
    process, not from a model or candidate-generated report. The oracle never
    executes code and cannot certify isolation or an immutable source tree.
    """
    cases = {c.id:c for c in suite_cases(extended)}
    if case_id not in cases:
        raise ValueError('unknown_case')
    case = cases[case_id]
    if (not isinstance(stdout,str) or not isinstance(stderr,str) or type(exit_code) is not int
            or not isinstance(input_before,bytes) or not isinstance(input_after,bytes)):
        raise ValueError('invalid_observation')
    if input_before != case.csv.encode('utf-8') or input_before != input_after:
        return 'input_changed_or_mismatched'
    if case.expected is None:
        if case_id=="combined" and not any(
            re.search(r"\b(?:row|line)\s*[:#]?\s*2\b",line,re.I)
            and re.search(r"\bamount\b",line,re.I)
            and re.search(r"\b(?:invalid|nonnumeric|non-numeric|not a number|decimal|numeric|number expected|not a valid number)\b",line,re.I)
            for line in stderr.splitlines()
        ):
            return 'missing_diagnostic'
        if exit_code <= 0 or stdout != '':
            return 'invalid_input_not_rejected_atomically'
        if any((not re.search(r"\b(?:row|line)\s*[:#]?\s*" + re.escape(token) + r"\b", stderr, re.I)
                if token.isdecimal() else (
                   not any(term in stderr.casefold() for term in ("invalid","expected a decimal number"))
                   if case_id=="invalid_amount" and token=="invalid" else False if case_id=="combined" and token=="invalid" else token.casefold() not in stderr.casefold()))
               for token in case.diagnostic):
            return 'missing_diagnostic'
        return 'passed'
    if exit_code != 0 or stderr.strip():
        return 'valid_input_failed'
    def unique(pairs):
        result = {}
        for key,value in pairs:
            if key in result:
                raise ValueError('duplicate_json_key')
            result[key] = value
        return result
    try:
        actual = json.loads(stdout, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return 'invalid_report'
    expected = [{'category':name,'amount':amount,'currency':'AUD'} for name,amount in case.expected]
    return 'passed' if actual == expected else 'incorrect_report'


def assess_suite(observations, *, extended=False):
    """Require every synthetic case exactly once, no skips or substitutes."""
    if not isinstance(observations,list) or len(observations) != len(suite_cases(extended)):
        raise ValueError('incomplete_case_set')
    rows = {}
    for row in observations:
        if not isinstance(row,dict) or set(row) != {'case_id','exit_code','stdout','stderr','input_before','input_after'}:
            raise ValueError('invalid_observation')
        key = row['case_id']
        if key in rows:
            raise ValueError('duplicate_case')
        rows[key] = assess_case(**row,extended=extended)
    if set(rows) != {c.id for c in suite_cases(extended)}:
        raise ValueError('incomplete_case_set')
    return {'checks':rows, 'behavioral_checks_passed': all(v=='passed' for v in rows.values()),
            'native_acceptance':'pending', 'isolation_verified':False, 'integration_authorised':False}

# A separate version preserves the exact 14-case historical goal digest.
EXTENDED = CASES + (
    Case('bare_quote','category,amount\na,1\nbo"oks,10.00\n',diagnostic=('3',)),
    Case('broken_multiline','category,amount\na,1\n"foo\nbar,2\n',diagnostic=('3',)),
    Case('escaped_quote','category,amount\n"bo""oks",10.00\n',(('bo"oks','10.00'),)),
    Case('quoted_lines','category,amount\n"foo\nbar",2\n',(('foo\nbar','2.00'),)),
    Case('quoted_comma','category,amount\r\n"books, art",1\r\n',(('books, art','1.00'),)),
)

# Versioned separately to preserve historical evidence.
BOUNDARY = EXTENDED + (
    Case('combined','category,amount\na,invalid,extra\n',diagnostic=('2','amount','invalid')),
    Case('empty_amount','category,amount\na,\n',diagnostic=('2','amount')),
    Case('duplicate_header','category,amount,amount\na,1,2\n',diagnostic=('1','amount')),
    Case('large_total','category,amount\na,'+'9'*36+'.99\na,0.01\n',(('a','1'+'0'*36+'.00'),)),
    Case('core_parallel','category,amount\na,1\na,2\n',(('a','3.00'),)),
)

def suite_cases(version):
    return BOUNDARY if version=="boundary" else EXTENDED if version else CASES

# Trusted test driver runs only inside the existing candidate isolation.
CORE_PROBE = """
import csv, sys, json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
sys.path.insert(0,sys.argv[1])
original_limit=csv.field_size_limit
limit=original_limit()
mutations=[]
def read_limit(*args,**kwargs):
    if args or kwargs:
        mutations.append(True)
        raise RuntimeError("process-wide field limit mutation")
    return original_limit()
csv.field_size_limit=read_limit
from csv_core import aggregate
def check(i):
    key='x'*(131073+i)
    if aggregate('category,amount\\n'+key+',1\\n') != [dict(category=key,amount='1.00',currency='AUD')]:
        raise ValueError('large field')
    try: aggregate('category,amount\\na,invalid,extra\\n')
    except ValueError as exc:
        if 'amount' not in str(exc).lower(): raise
    else: raise ValueError('invalid accepted')
with ThreadPoolExecutor(4) as pool: list(pool.map(check,range(8)))
if mutations or csv.field_size_limit is not read_limit or original_limit()!=limit: raise ValueError('global mutation')
print(json.dumps(aggregate(Path(sys.argv[3]).read_text(encoding='utf8'))))
"""
