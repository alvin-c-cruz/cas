"""`flask integrity-check` -- headless data-integrity gate for the /deploy skill.

Exit code 0 = all findings ok; 1 = any violation. Flags:
  --json                     machine-readable output
  --dump-aggregates PATH     write current aggregates to PATH and exit 0
  --compare-aggregates PATH  load a baseline; run checks + aggregate drift; exit 1 on any failure
  --expect-new TABLE=COUNT   with --compare-aggregates: a NEW table the deploy's migration is known to fill with
                             exactly COUNT rows (repeatable). SN-GATE A, owner 15 Dec 2026: e.g. SLIP-NEW's
                             `--expect-new deposit_slip_forms=2`. Any other new data still fails.
"""
import json as _json

import click
from flask.cli import with_appcontext

from app import db
from app.integrity.checks import run_checks, compute_aggregates, compare_aggregates


def _parse_expect_new(values):
    out = {}
    for v in values:
        table, sep, count = v.partition('=')
        if not sep or not table.strip() or not count.strip().isdigit():
            raise click.BadParameter(f'"{v}": give TABLE=COUNT, e.g. deposit_slip_forms=2', param_hint='--expect-new')
        out[table.strip()] = int(count)
    return out


@click.command('integrity-check')
@click.option('--json', 'as_json', is_flag=True, help='Machine-readable JSON output.')
@click.option('--dump-aggregates', 'dump_path', type=click.Path(), default=None,
              help='Write current aggregates to PATH and exit 0.')
@click.option('--compare-aggregates', 'compare_path', type=click.Path(exists=True), default=None,
              help='Load a baseline aggregates file; run checks + drift; exit 1 on any failure.')
@click.option('--expect-new', 'expect_new', multiple=True, callback=lambda ctx, param, value: _parse_expect_new(value),
              help='TABLE=COUNT: a new table the migration fills with exactly COUNT rows (repeatable).')
@with_appcontext
def integrity_check_cmd(as_json, dump_path, compare_path, expect_new):
    session = db.session
    if dump_path:
        with open(dump_path, 'w', encoding='utf-8') as fh:
            _json.dump(compute_aggregates(session), fh, indent=2)
        click.echo(f'aggregates written to {dump_path}')
        return
    findings = run_checks(session)
    if compare_path:
        with open(compare_path, encoding='utf-8') as fh:
            before = _json.load(fh)
        findings += compare_aggregates(before, compute_aggregates(session), session=session,
                                       expected_new=expect_new)
    ok = all(f['ok'] for f in findings)
    if as_json:
        click.echo(_json.dumps({'ok': ok, 'findings': findings}, indent=2))
    else:
        tag = {'ok': 'OK ', 'bad': 'BAD', 'note': 'NOTE'}
        for f in findings:
            click.echo(f"[{tag[f['level']]}] {f['check']}: {f['detail']}")
        click.echo('INTEGRITY OK' if ok else 'INTEGRITY FAILED')
    raise SystemExit(0 if ok else 1)
