#!/usr/bin/env python3
"""Render and optionally send a read-only FPL status email through Gmail SMTP."""

from __future__ import annotations

import argparse
import html
import json
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from pathlib import Path
from typing import Any, Mapping


SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def _recipient_addresses(value: str) -> list[str]:
    addresses = [address for _, address in getaddresses([value]) if address]
    if not addresses:
        raise ValueError("EMAIL_TO must contain at least one valid address")
    return addresses


def _deadline_label(status: Mapping[str, Any]) -> str:
    gameweek = status.get("gameweek", {})
    return gameweek.get("deadline_time_local") or gameweek.get("deadline_time_utc") or "not published"


def _points_explanation(recommendation: Mapping[str, Any]) -> list[str]:
    comparison = recommendation.get("points_comparison") or {}
    if not comparison.get("available"):
        return ["Projected gain versus keeping the squad is unavailable for this report."]
    weeks = comparison["weeks"]
    lines = ["Projected points: plan versus keeping your squad"]
    for week in weeks:
        lines.append(
            f"GW{week['gameweek']}: plan {week['recommended_points']:.1f}, "
            f"keep {week['keep_points']:.1f}; gross gain {week['gross_gain']:+.1f}, "
            f"hit {week['hit_cost']:.1f}, net gain {week['net_gain']:+.1f}."
        )
    lines.append(
        f"Whole plan GW{weeks[0]['gameweek']}-GW{weeks[-1]['gameweek']}: "
        f"{comparison['horizon_net_gain']:+.1f} projected points after hits."
    )
    lines.append(comparison["method"])
    lines.append(
        f"Solver status: plan {comparison['plan_solver_status']}; "
        f"keep-squad baseline {comparison['baseline_solver_status']}."
    )
    for direction, players in (("Sell", recommendation.get("transfers_out", [])),
                               ("Buy", recommendation.get("transfers_in", []))):
        for player in players:
            if player.get("expected_points") is not None:
                lines.append(
                    f"{direction} {player['player_name']}: "
                    f"{player['expected_points']:.1f} projected next-GW player points "
                    "(before lineup/captain weighting)."
                )
    return lines


def _render_advice_email(
    status: Mapping[str, Any],
    advice: Mapping[str, Any],
    summary_payload: Mapping[str, Any] | None,
) -> tuple[str, str, str]:
    if advice.get("read_only") is not True or advice.get("advisory_only") is not True:
        raise ValueError("Refusing to email advice not marked read_only and advisory_only")
    recommendation = advice.get("recommendation", {})
    points_lines = _points_explanation(recommendation)
    notification = advice.get("notification_context") or {}
    reason_labels = {
        "first_recommendation_for_gameweek": "First recommendation for this gameweek",
        "owned_availability_changed": "An owned player's availability changed",
        "recommendation_changed": "The recalculated transfer, lineup, or chip advice changed",
    }
    update_lines = [reason_labels[reason] for reason in notification.get("reasons", [])
                    if reason in reason_labels]
    if update_lines:
        points_lines.insert(0, "Why this email: " + "; ".join(update_lines) + ".")
    assumptions = advice.get("assumptions", {})
    gameweek = advice.get("target_gameweek")
    hours = advice.get("hours_to_deadline")
    timing = f" — {hours:.0f}h to deadline" if isinstance(hours, (int, float)) else ""
    subject = f"[FPL] GW{gameweek} recommendations{timing}"
    summary = (summary_payload or {}).get("summary") or advice.get("deterministic_summary", "")
    summary_label = "AI commentary" if (summary_payload or {}).get("used_ai") else "Summary"
    transfers_out = recommendation.get("transfers_out", [])
    transfers_in = recommendation.get("transfers_in", [])
    transfer_lines = [
        f"- {outgoing.get('player_name')} → {incoming.get('player_name')}"
        for outgoing, incoming in zip(transfers_out, transfers_in)
    ] or ["- No transfer; roll if the stated assumptions match your team."]
    starters = recommendation.get("starting_xi", [])
    captain = recommendation.get("captain", {}).get("player_name")
    vice = recommendation.get("vice_captain", {}).get("player_name")
    bench = recommendation.get("bench", [])
    chip_advice = recommendation.get("chip_advice", {})
    active_chip = chip_advice.get("recommended") or {}
    free_hit_active = active_chip.get("chip") == "free_hit" and active_chip.get("gameweek") == gameweek
    boost_setup = active_chip.get("chip") == "bench_boost" and active_chip.get("gameweek") == gameweek and "setup_gain" in active_chip
    chip_lines = []
    chip_label = "Free Hit" if free_hit_active else "Bench Boost"
    if free_hit_active or boost_setup:
        summary = f"{chip_label} is recommended for this deadline. The chip plan and ordinary-transfer fallback are below."
        summary_label = "Summary"
        chip_lines.append(
            f"Projected gain versus the ordinary-transfer plan: {float(active_chip['gross_gain']):+.1f} points."
        )
        if boost_setup:
            chip_lines.append(f"Bench Boost setup adds {active_chip['setup_gain']:+.1f} points versus boosting the ordinary lineup.")
            chip_lines.append("Use these permanent moves for Bench Boost. The setup uses free transfers only.")
            outgoing = active_chip.get("transfers_out", [])
            incoming = active_chip.get("transfers_in", [])
            if incoming:
                chip_lines.append("Bench Boost transfers out: " + ", ".join(row["player_name"] for row in outgoing))
                chip_lines.append("Bench Boost transfers in: " + ", ".join(row["player_name"] for row in incoming))
            else:
                chip_lines.append("Keep the current squad for Bench Boost.")
        target = active_chip.get("target_squad") or []
        if target:
            outgoing = active_chip.get("temporary_transfers_out", [])
            incoming = active_chip.get("temporary_transfers_in", [])
            if outgoing and incoming:
                chip_lines.extend([
                    f"Temporary transfers out ({len(outgoing)}): {', '.join(outgoing)}",
                    f"Temporary transfers in ({len(incoming)}): {', '.join(incoming)}",
                ])
            def player_label(row: Mapping[str, Any]) -> str:
                armband = " (C)" if row.get("is_captain") else " (VC)" if row.get("is_vice_captain") else ""
                return row["player_name"] + armband

            chip_lines.append(f"{chip_label} starting XI: " + ", ".join(
                player_label(row) for row in target if row["role"] == "starting_xi"
            ))
            chip_lines.append(f"{chip_label} bench order: " + ", ".join(
                player_label(row)
                for row in sorted(target, key=lambda row: row["bench_order"])
                if row["role"] != "starting_xi"
            ))
        else:
            chip_lines.append("This report predates the Free Hit squad output. Use a fresh report for the temporary lineup.")
        chip_lines.append(f"Use the fallback below only if you skip {chip_label}.")
        for case in chip_advice.get("free_hit_bench_boost_comparison", []):
            if case.get("hypothetical"):
                continue
            first, second = case["schedule"]
            first_chip = first["chip"].replace("_", " ").title()
            second_chip = second["chip"].replace("_", " ").title()
            chip_lines.append(
                f"GW{first['gameweek']} {first_chip} → GW{second['gameweek']} {second_chip}: "
                f"{case['projected_points']:.1f} projected points across both weeks "
                f"({second['free_transfers_before']} free transfer(s) entering GW{second['gameweek']})."
            )
    wildcard = active_chip
    wildcard_lines = []
    if wildcard.get("chip") == "wildcard" and wildcard.get("gameweek") == gameweek:
        valuation = wildcard.get("valuation_gameweeks") or []
        span = f"GW{valuation[0]}–GW{valuation[-1]}" if valuation else "the modeled horizon"
        wildcard_lines = [
            f"Why Wildcard: {float(wildcard['gross_gain']):+.1f} projected points over {span} "
            "versus the ordinary-transfer plan; "
            f"{float(wildcard['near_term_gain']):+.1f} in the first "
            f"{wildcard['near_term_gameweeks']} Gameweeks. "
            f"Saving the chip is valued at {float(wildcard['reserve_value']):.1f} points, "
            f"leaving {float(wildcard['net_gain']):+.1f} net in the planner's comparison.",
            f"The modeled target changes {wildcard.get('squad_changes_required', 'unknown')} "
            f"of 15 players; {wildcard.get('free_transfers_now', 'unknown')} free transfer(s) "
            "are assumed available now.",
            "The transfers listed above are the ordinary-transfer fallback, not the Wildcard moves.",
        ]
        target = wildcard.get("target_squad") or []
        if target:
            ordered = sorted(target, key=lambda row: (row.get('role') != 'starting_xi', row.get('bench_order', 0), row['player_name']))
            wildcard_lines.append("Modeled Wildcard squad: " + ", ".join(
                row['player_name'] + (" (C)" if row.get('is_captain') else " (VC)" if row.get('is_vice_captain') else "")
                for row in ordered
            ))
        else:
            wildcard_lines.append("This report does not include the 15-player Wildcard target; do not treat it as a complete Wildcard plan.")
        wildcard_lines.append("Five-week forecasts and chip reserve values are estimates; reassess before activation.")
    chip_period = chip_advice.get("chip_period") or {}
    transfer_heading = "Ordinary-transfer fallback" if wildcard_lines or chip_lines else "Transfers"
    ordinary_prefix = "Fallback " if chip_lines else ""
    headline_label = "Fallback advice" if chip_lines else "Primary advice"
    chip_period_text = (
        f"Active chip set: GW{chip_period.get('start_gameweek')}-"
        f"GW{chip_period.get('end_gameweek')} (expires at the GW"
        f"{chip_period.get('end_gameweek')} deadline)"
        if chip_period.get("start_gameweek") is not None
        and chip_period.get("end_gameweek") is not None
        else "Active chip-set period unavailable"
    )
    chip_schedule = chip_advice.get("tentative_schedule", [])
    chip_schedule_text = "; ".join(
        f"{str(row.get('chip')).replace('_', ' ').title()} GW{row.get('gameweek')}"
        for row in chip_schedule
    ) or "No future chip slot currently clears the planning threshold"
    diagnostics = chip_advice.get("solver_diagnostics") or {}
    solver_parts = []
    if diagnostics.get("transfer_plan"):
        solver_parts.append(f"transfer plan {diagnostics['transfer_plan']}")
    if diagnostics.get("chip_baseline"):
        solver_parts.append(f"chip baseline {diagnostics['chip_baseline']}")
    solver_parts.extend(
        f"Free Hit GW{row['gameweek']} {row['solver_status']}"
        for row in diagnostics.get("free_hit", [])
        if row.get("gameweek") is not None and row.get("solver_status")
    )
    solver_text = "Solver checks: " + "; ".join(solver_parts) if solver_parts else ""
    if any("FEASIBLE" in part for part in solver_parts):
        solver_text += ". FEASIBLE is valid but not proven optimal."
    expiry_note = (
        "The forecast covers chip expiry; no beyond-expiry saving value is charged "
        "for Free Hit, Triple Captain or Bench Boost."
        if chip_advice.get("expiry_aware_reserves") else ""
    )
    conflicts = recommendation.get("opponent_conflicts", [])
    flags = [
        player for player in status.get("squad", {}).get("players", [])
        if player.get("availability") != "available"
    ]
    flag_lines = [
        f"- {player.get('player_name')}: {player.get('availability')}"
        + (f" — {player.get('news')}" if player.get("news") else "")
        for player in flags
    ] or ["- None"]
    conflict_lines = [
        f"- {row.get('attacking_player')} vs {row.get('defensive_player')} "
        f"({float(row.get('penalty_points', 0)):.2f}-point soft penalty)"
        for row in conflicts
    ] or ["- None in the recommended starting XI"]
    text_body = "\n".join([
        f"FPL GW{gameweek} recommendations",
        "",
        str(summary),
        "",
        f"Deadline: {advice.get('deadline_time_local')}",
        *([f"{chip_label} plan for this deadline", *chip_lines, ""] if chip_lines else []),
        f"{headline_label}: {recommendation.get('headline')}",
        f"Transfer hit: {recommendation.get('hit_cost_points', 0):g} points",
        f"Projected bank after moves: £{recommendation.get('bank_after_millions', 0):.1f}m",
        "",
        f"{transfer_heading}:",
        *transfer_lines,
        "",
        *points_lines,
        "",
        f"{ordinary_prefix}Starting XI: {', '.join(str(row.get('player_name')) for row in starters)}",
        f"{ordinary_prefix}Captain: {captain}",
        f"{ordinary_prefix}Vice-captain: {vice}",
        f"{ordinary_prefix}Bench order: {', '.join(str(row.get('player_name')) for row in bench)}",
        f"Chip advice: {chip_advice.get('recommendation') or 'No chip recommendation available'}",
        *wildcard_lines,
        chip_period_text,
        f"Tentative chip schedule: {chip_schedule_text}",
        expiry_note,
        solver_text,
        "",
        "Opposing-player overlaps:",
        *conflict_lines,
        "",
        "Availability flags:",
        *flag_lines,
        "",
        f"Assumed free transfers: {assumptions.get('free_transfers_assumed')}",
        str(assumptions.get("public_squad_warning") or ""),
        str(assumptions.get("free_transfer_warning") or ""),
        str(assumptions.get("selling_price_warning") or ""),
        "",
        "Advisory only: review and apply any changes manually in FPL.",
    ]) + "\n"

    def escaped(value: Any) -> str:
        return html.escape(str(value))

    chip_html = ""
    if chip_lines:
        chip_html = f'<h2 style="font-size:18px">{chip_label} plan for this deadline</h2>'
        chip_html += "".join(f"<p>{escaped(line)}</p>" for line in chip_lines)

    transfers_html = "".join(
        f"<li>{escaped(outgoing.get('player_name'))} → {escaped(incoming.get('player_name'))}</li>"
        for outgoing, incoming in zip(transfers_out, transfers_in)
    ) or "<li>No transfer; roll if the stated assumptions match your team.</li>"
    points_html = "".join(f"<p>{escaped(line)}</p>" for line in points_lines)
    flags_html = "".join(
        f"<li><strong>{escaped(player.get('player_name'))}</strong>: {escaped(player.get('availability'))}"
        f"{' — ' + escaped(player.get('news')) if player.get('news') else ''}</li>"
        for player in flags
    ) or "<li>None</li>"
    starters_html = "".join(f"<li>{escaped(row.get('player_name'))} ({escaped(row.get('position'))})</li>" for row in starters)
    bench_html = "".join(
        f"<li>{escaped(row.get('player_name'))} ({escaped(row.get('position'))})</li>" for row in bench
    )
    conflicts_html = "".join(
        f"<li>{escaped(row.get('attacking_player'))} vs {escaped(row.get('defensive_player'))} "
        f"({escaped(format(float(row.get('penalty_points', 0)), '.2f'))}-point soft penalty)</li>"
        for row in conflicts
    ) or "<li>None in the recommended starting XI</li>"
    html_body = f"""<!doctype html>
<html lang="en">
  <body style="font-family:Arial,sans-serif;line-height:1.5;color:#17202a">
    <h1 style="font-size:22px">FPL GW{escaped(gameweek)} recommendations</h1>
    <p style="padding:12px;background:#e8f4fd"><strong>{escaped(summary_label)}:</strong> {escaped(summary)}</p>
    <p><strong>Deadline:</strong> {escaped(advice.get('deadline_time_local'))}</p>
    {chip_html}
    <p><strong>{headline_label}:</strong> {escaped(recommendation.get('headline'))}<br>
       <strong>Transfer hit:</strong> {escaped(recommendation.get('hit_cost_points', 0))} points<br>
       <strong>Projected bank:</strong> £{escaped(f"{recommendation.get('bank_after_millions', 0):.1f}")}m</p>
    <h2 style="font-size:18px">{transfer_heading}</h2><ul>{transfers_html}</ul>
    <h2 style="font-size:18px">What could these moves gain?</h2>{points_html}
    <h2 style="font-size:18px">{ordinary_prefix}Starting XI</h2><ul>{starters_html}</ul>
    <p><strong>{ordinary_prefix}Captain:</strong> {escaped(captain)}<br><strong>{ordinary_prefix}Vice-captain:</strong> {escaped(vice)}</p>
    <h2 style="font-size:18px">{ordinary_prefix}Bench order</h2><ol>{bench_html}</ol>
    <p><strong>Chip advice:</strong> {escaped(chip_advice.get('recommendation') or 'No chip recommendation available')}<br>
       <strong>{escaped(chip_period_text)}</strong><br>
       Tentative schedule: {escaped(chip_schedule_text)}</p>
    {f'<p>{escaped(expiry_note)}</p>' if expiry_note else ''}
    {f'<p>{escaped(solver_text)}</p>' if solver_text else ''}
    {''.join(f'<p>{escaped(line)}</p>' for line in wildcard_lines)}
    <h2 style="font-size:18px">Opposing-player overlaps</h2><ul>{conflicts_html}</ul>
    <h2 style="font-size:18px">Availability flags</h2><ul>{flags_html}</ul>
    <div style="padding:12px;background:#fff4ce">
      <strong>Important assumptions</strong>
      <ul>
        <li>Free transfers assumed: {escaped(assumptions.get('free_transfers_assumed'))}</li>
        <li>{escaped(assumptions.get('public_squad_warning'))}</li>
        <li>{escaped(assumptions.get('free_transfer_warning'))}</li>
        <li>{escaped(assumptions.get('selling_price_warning'))}</li>
      </ul>
    </div>
    <p><strong>Advisory only:</strong> review and apply changes manually in FPL.</p>
  </body>
</html>
"""
    return subject, text_body, html_body


def render_email(
    status: Mapping[str, Any],
    advice: Mapping[str, Any] | None = None,
    summary_payload: Mapping[str, Any] | None = None,
) -> tuple[str, str, str]:
    """Return a deterministic subject, plain text, and HTML body."""
    if status.get("read_only") is not True:
        raise ValueError("Refusing to email a status payload not marked read_only=true")
    if advice is not None:
        return _render_advice_email(status, advice, summary_payload)

    gameweek = status.get("gameweek", {})
    next_event = gameweek.get("next") or {}
    squad = status.get("squad", {})
    decision = status.get("decision", {})
    next_id = next_event.get("id")
    next_label = f"GW{next_id}" if next_id is not None else "season status"
    deadline = _deadline_label(status)
    source_event = squad.get("source_event_id")
    players = squad.get("players", [])
    flagged = [player for player in players if player.get("availability") != "available"]

    subject = f"[FPL] Email delivery test — {next_label}"
    source_note = (
        f"The squad is the public lineup locked at the GW{source_event} deadline. "
        "Transfers made since that deadline are not visible through the public API."
        if source_event is not None
        else "No public post-deadline squad was available."
    )
    flagged_lines = [
        f"- {player.get('player_name')}: {player.get('availability')}"
        + (f" — {player.get('news')}" if player.get("news") else "")
        for player in flagged
    ] or ["- None"]
    player_lines = [
        f"- {player.get('position')}: {player.get('player_name')} ({player.get('team')})"
        for player in players
    ]
    text_body = "\n".join([
        "FPL email delivery test",
        "",
        "This message verifies GitHub Actions → Gmail delivery. It is not a transfer recommendation.",
        f"Next deadline: {deadline}",
        f"Decision: {decision.get('action', 'unknown')} — {decision.get('reason', '')}",
        f"Published squad players: {squad.get('player_count', len(players))}",
        "",
        "Availability flags:",
        *flagged_lines,
        "",
        "Published squad:",
        *player_lines,
        "",
        source_note,
        "No transfers, chips, captaincy changes, or lineup changes were submitted.",
    ]) + "\n"

    def escaped(value: Any) -> str:
        return html.escape(str(value))

    flagged_html = "".join(
        f"<li><strong>{escaped(player.get('player_name'))}</strong>: "
        f"{escaped(player.get('availability'))}"
        f"{' — ' + escaped(player.get('news')) if player.get('news') else ''}</li>"
        for player in flagged
    ) or "<li>None</li>"
    players_html = "".join(
        f"<li>{escaped(player.get('position'))}: {escaped(player.get('player_name'))} "
        f"({escaped(player.get('team'))})</li>"
        for player in players
    )
    html_body = f"""<!doctype html>
<html lang="en">
  <body style="font-family:Arial,sans-serif;line-height:1.5;color:#17202a">
    <h1 style="font-size:22px">FPL email delivery test</h1>
    <p>This verifies GitHub Actions → Gmail delivery. It is <strong>not</strong> a transfer recommendation.</p>
    <p><strong>Next deadline:</strong> {escaped(deadline)}<br>
       <strong>Decision:</strong> {escaped(decision.get('action', 'unknown'))} — {escaped(decision.get('reason', ''))}<br>
       <strong>Published squad players:</strong> {escaped(squad.get('player_count', len(players)))}</p>
    <h2 style="font-size:18px">Availability flags</h2>
    <ul>{flagged_html}</ul>
    <h2 style="font-size:18px">Published squad</h2>
    <ul>{players_html}</ul>
    <p style="padding:12px;background:#fff4ce"><strong>Data limitation:</strong> {escaped(source_note)}</p>
    <p>No transfers, chips, captaincy changes, or lineup changes were submitted.</p>
  </body>
</html>
"""
    return subject, text_body, html_body


def build_message(
    subject: str,
    text_body: str,
    html_body: str,
    sender: str,
    recipients: list[str],
) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr(("FPL Advisor", sender))
    message["To"] = ", ".join(recipients)
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    return message


def send_message(message: EmailMessage, username: str, app_password: str) -> None:
    context = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context, timeout=30) as smtp:
        smtp.login(username, app_password)
        smtp.send_message(message)


def main() -> None:
    parser = argparse.ArgumentParser(description="Render or send the FPL status email")
    parser.add_argument("--status", default="artifacts/fpl_status.json")
    parser.add_argument("--advice", help="Optional recommendation JSON")
    parser.add_argument("--summary", help="Optional deterministic/Gemini summary JSON")
    parser.add_argument("--preview-dir", default="artifacts/email_preview")
    parser.add_argument("--send", action="store_true", help="Send through Gmail SMTP after rendering")
    args = parser.parse_args()

    status = json.loads(Path(args.status).read_text(encoding="utf-8"))
    advice = json.loads(Path(args.advice).read_text(encoding="utf-8")) if args.advice else None
    summary_payload = json.loads(Path(args.summary).read_text(encoding="utf-8")) if args.summary else None
    subject, text_body, html_body = render_email(status, advice, summary_payload)
    preview = Path(args.preview_dir)
    preview.mkdir(parents=True, exist_ok=True)
    (preview / "subject.txt").write_text(subject + "\n", encoding="utf-8")
    (preview / "body.txt").write_text(text_body, encoding="utf-8")
    (preview / "body.html").write_text(html_body, encoding="utf-8")

    sent = False
    recipient_count = 0
    if args.send:
        required = ("SMTP_USERNAME", "SMTP_APP_PASSWORD", "EMAIL_TO")
        missing = [name for name in required if not os.environ.get(name)]
        if missing:
            raise SystemExit(f"Missing required email secret(s): {', '.join(missing)}")
        username = os.environ["SMTP_USERNAME"].strip()
        app_password = os.environ["SMTP_APP_PASSWORD"].replace(" ", "")
        recipients = _recipient_addresses(os.environ["EMAIL_TO"])
        message = build_message(subject, text_body, html_body, username, recipients)
        send_message(message, username, app_password)
        sent = True
        recipient_count = len(recipients)

    print(json.dumps({
        "preview_dir": str(preview),
        "subject": subject,
        "sent": sent,
        "recipient_count": recipient_count,
    }, indent=2))


if __name__ == "__main__":
    main()
