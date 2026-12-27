import unittest
from unittest import mock

import send_fpl_email as emailer


def sample_status():
    return {
        "read_only": True,
        "gameweek": {
            "next": {"id": 4},
            "deadline_time_local": "2026-09-12T05:30:00-07:00",
        },
        "squad": {
            "source_event_id": 3,
            "player_count": 2,
            "players": [
                {"position": "GK", "player_name": "Safe", "team": "Alpha", "availability": "available"},
                {
                    "position": "MID",
                    "player_name": "Risk & Co",
                    "team": "Beta",
                    "availability": "doubtful",
                    "news": "Knock <25%>",
                },
            ],
        },
        "decision": {"action": "no_action", "reason": "Monitoring."},
    }


class EmailRenderTests(unittest.TestCase):
    def test_points_comparison_reaches_both_email_formats(self):
        from test_fpl_advice import sample_inputs
        from build_fpl_advice import build_advice
        status, plan, rows = sample_inputs()
        plan["points_comparison"] = {
            "available": True,
            "weeks": [{"gameweek": 4, "recommended_points": 60, "keep_points": 54,
                       "gross_gain": 6, "hit_cost": 4, "net_gain": 2}],
            "horizon_net_gain": 2, "plan_solver_status": "FEASIBLE",
            "baseline_solver_status": "OPTIMAL", "method": "No chips <included>.",
        }
        advice = build_advice(status, plan, rows)
        advice["notification_context"] = {"reasons": ["recommendation_changed"]}
        _, plain, html = emailer.render_email(status, advice)
        self.assertIn("net gain +2.0", plain)
        self.assertIn("net gain +2.0", html)
        self.assertIn("No chips &lt;included&gt;", html)
        self.assertIn("Why this email", plain)
        self.assertIn("FEASIBLE", plain)

    def test_renders_advice_when_present(self):
        advice = {
            "read_only": True,
            "advisory_only": True,
            "target_gameweek": 4,
            "hours_to_deadline": 20,
            "deadline_time_local": "2026-09-12T05:30:00-07:00",
            "deterministic_summary": "Make the stated move.",
            "recommendation": {
                "headline": "Make 1 transfer(s): Old → New",
                "hit_cost_points": 0,
                "bank_after_millions": 0.5,
                "transfers_out": [{"player_name": "Old"}],
                "transfers_in": [{"player_name": "New"}],
                "starting_xi": [{"player_name": f"Starter {index}", "position": "MID"} for index in range(1, 12)],
                "captain": {"player_name": "Starter 1"},
                "vice_captain": {"player_name": "Starter 2"},
                "bench": [{"player_name": f"Bench {index}", "position": "DEF"} for index in range(1, 5)],
                "chip_advice": {
                    "recommendation": "Save all chips",
                    "expiry_aware_reserves": True,
                    "solver_diagnostics": {
                        "transfer_plan": "FEASIBLE",
                        "chip_baseline": "FEASIBLE",
                        "free_hit": [{"gameweek": 4, "solver_status": "FEASIBLE"}],
                    },
                    "tentative_schedule": [
                        {"chip": "triple_captain", "gameweek": 7},
                    ],
                    "chip_period": {"start_gameweek": 1, "end_gameweek": 19},
                },
            },
            "assumptions": {
                "free_transfers_assumed": 1,
                "public_squad_warning": "Locked squad only.",
                "free_transfer_warning": "Free transfers unknown.",
                "selling_price_warning": "Current prices used.",
            },
        }
        summary = {"used_ai": True, "summary": "AI summary from fixed facts."}
        subject, text_body, html_body = emailer.render_email(sample_status(), advice, summary)
        self.assertEqual(subject, "[FPL] GW4 recommendations — 20h to deadline")
        self.assertIn("Old → New", text_body)
        self.assertIn("expires at the GW19 deadline", text_body)
        self.assertIn("Triple Captain GW7", text_body)
        self.assertIn("no beyond-expiry saving value", text_body)
        self.assertIn("Free Hit GW4 FEASIBLE", text_body)
        self.assertIn("FEASIBLE is valid but not proven optimal", html_body)
        self.assertIn("AI commentary", html_body)
        self.assertIn("Advisory only", html_body)

    def test_render_includes_source_warning_and_escapes_html(self):
        subject, text_body, html_body = emailer.render_email(sample_status())
        self.assertEqual(subject, "[FPL] Email delivery test — GW4")
        self.assertIn("locked at the GW3 deadline", text_body)
        self.assertIn("Risk &amp; Co", html_body)
        self.assertIn("Knock &lt;25%&gt;", html_body)

    def test_wildcard_email_explains_gain_and_fallback(self):
        status = sample_status()
        advice = {
            'read_only': True, 'advisory_only': True, 'target_gameweek': 8,
            'recommendation': {
                'headline': 'Make 1 transfer', 'transfers_out': [], 'transfers_in': [],
                'chip_advice': {'recommendation': 'Use wildcard in GW8', 'recommended': {
                    'chip': 'wildcard', 'gameweek': 8, 'gross_gain': 19.425,
                    'near_term_gain': 16.989, 'near_term_gameweeks': 3,
                    'valuation_gameweeks': [8, 9, 10, 11, 12],
                    'reserve_value': 15.0, 'net_gain': 4.425,
                    'squad_changes_required': 11, 'free_transfers_now': 1,
                    'target_squad': [{'player_name': 'Haaland', 'role': 'starting_xi',
                                      'bench_order': 0, 'is_captain': True}],
                }},
            }, 'assumptions': {},
        }
        _, plain, html = emailer.render_email(status, advice)
        self.assertIn('+19.4 projected points over GW8–GW12', plain)
        self.assertIn('+4.4 net', plain)
        self.assertIn('ordinary-transfer fallback', plain)
        self.assertIn('Haaland (C)', html)

    def test_free_hit_email_shows_temporary_squad_before_ordinary_fallback(self):
        from build_fpl_advice import build_advice
        from test_fpl_advice import sample_inputs

        status, plan, rows = sample_inputs()
        chip = {
            "chip": "free_hit", "gameweek": 4, "gross_gain": 1.697,
            "temporary_transfers_out": ["Old"],
            "temporary_transfers_in": ["Temp & Co"],
            "target_squad": [
                {"player_name": "Temp & Co", "role": "starting_xi", "bench_order": 0, "is_captain": True},
                {"player_name": "Backup", "role": "bench_gk", "bench_order": 4},
                {"player_name": "First sub", "role": "bench", "bench_order": 1},
            ],
        }
        plan["chip_advice"].update(recommendation="Use free_hit in GW4", recommended=chip)
        advice = build_advice(status, plan, rows)
        _, plain, html = emailer.render_email(status, advice, {"summary": "Make ordinary transfer"})
        self.assertIn("+1.7 points", plain)
        self.assertIn("Temporary transfers in (1): Temp & Co", plain)
        self.assertIn("Free Hit starting XI: Temp &amp; Co (C)", html)
        self.assertIn("Free Hit bench order: First sub, Backup", plain)
        self.assertLess(plain.index("Free Hit plan for this deadline"), plain.index("Old → New"))
        self.assertIn("Ordinary-transfer fallback", html)
        self.assertIn("Fallback Starting XI", html)
        self.assertNotIn("Make ordinary transfer", plain)

        del chip["target_squad"]
        _, plain, _ = emailer.render_email(status, build_advice(status, plan, rows))
        self.assertIn("Use a fresh report for the temporary lineup", plain)
        self.assertIn("Ordinary-transfer fallback", plain)

    def test_rejects_payload_without_read_only_marker(self):
        with self.assertRaisesRegex(ValueError, "read_only"):
            emailer.render_email({"read_only": False})

    def test_bench_boost_setup_labels_permanent_changes_and_fallback(self):
        from build_fpl_advice import build_advice
        from test_fpl_advice import sample_inputs

        status, plan, rows = sample_inputs()
        plan["chip_advice"]["recommended"] = {
            "chip": "bench_boost", "gameweek": 4, "gross_gain": 10.0, "setup_gain": 3.5,
            "transfers_out": [{"player_name": "Dúbravka"}],
            "transfers_in": [{"player_name": "Playing keeper"}],
            "target_squad": [{"player_name": "Playing keeper", "role": "bench_gk", "bench_order": 4}],
        }
        _, plain, html = emailer.render_email(status, build_advice(status, plan, rows))
        self.assertIn("Bench Boost transfers out: Dúbravka", plain)
        self.assertIn("Bench Boost transfers in: Playing keeper", html)
        self.assertIn("Bench Boost setup adds +3.5 points", plain)
        self.assertIn("Ordinary-transfer fallback", plain)

    def test_builds_multipart_message(self):
        subject, text_body, html_body = emailer.render_email(sample_status())
        message = emailer.build_message(subject, text_body, html_body, "sender@example.com", ["to@example.com"])
        self.assertEqual(message["To"], "to@example.com")
        self.assertTrue(message.is_multipart())
        self.assertEqual(len(message.get_payload()), 2)

    @mock.patch("send_fpl_email.smtplib.SMTP_SSL")
    def test_smtp_uses_tls_login_and_send(self, smtp_ssl):
        smtp = smtp_ssl.return_value.__enter__.return_value
        message = emailer.build_message("Subject", "Text", "<p>HTML</p>", "sender@example.com", ["to@example.com"])
        emailer.send_message(message, "sender@example.com", "app-password")
        smtp.login.assert_called_once_with("sender@example.com", "app-password")
        smtp.send_message.assert_called_once_with(message)


if __name__ == "__main__":
    unittest.main()
