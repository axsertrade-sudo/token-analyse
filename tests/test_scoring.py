import unittest

import scorer


class ScoringRegressionTests(unittest.TestCase):
    def test_base_unknown_security_does_not_look_safe(self):
        market = {
            "_pair_found": True,
            "_source_status": {
                "dexscreener": {"status": "ok", "detail": "Pair found", "confidence": 1.0}
            },
            "liquidity_usd": 2500,
            "market_cap": 40000,
            "volume_to_liquidity": 1.5,
            "pair_age_days": 2,
            "has_website": False,
            "has_socials": False,
        }
        onchain = {
            "_source_status": {
                "goplus": {"status": "error", "detail": "timeout", "confidence": 0.0},
                "base_rpc": {"status": "error", "detail": "timeout", "confidence": 0.0},
            },
            "is_honeypot": None,
            "is_mintable": None,
            "has_mint_function": None,
            "buy_tax_pct": None,
            "sell_tax_pct": None,
            "contract_renounced": None,
            "transfer_pausable": None,
            "top1_pct": None,
            "top10_pct": None,
            "holder_count": None,
            "unique_buyers": None,
            "unique_sellers": None,
            "buyer_seller_ratio": None,
            "suspicious_dump_wallets": None,
            "coordinated_buy_clusters": None,
            "whale_sell_dominance_pct": None,
            "token_age_days": None,
            "token_age_confidence": 0.0,
            "deployer_contract_count": None,
            "deployer_confidence": 0.0,
            "deployer_funded_by": None,
            "deployer_funded_by_type": "unknown",
            "can_take_back_ownership": None,
        }
        social = {
            "_source_status": {
                "github": {"status": "not_checked", "detail": "missing metadata", "confidence": 0.0}
            },
            "github_found": False,
            "github_confidence": 0.0,
        }

        risk = scorer.calculate_score("base", market, onchain, social)

        self.assertLess(risk["total_score"], 50)
        self.assertNotIn("Contract is not a honeypot", risk["green_flags"])
        self.assertNotIn("No mint function — supply cannot be inflated", risk["green_flags"])

        deployer_checks = risk["categories"]["deployer"]["checks"]
        safety_verdict = next(check for check in deployer_checks if check["name"] == "Safety verdict")
        self.assertEqual(safety_verdict["detail"], "GoPlus unavailable")

    def test_solana_missing_rugcheck_does_not_claim_clean(self):
        market = {
            "_pair_found": True,
            "_source_status": {
                "dexscreener": {"status": "ok", "detail": "Pair found", "confidence": 1.0}
            },
            "liquidity_usd": 5000,
            "market_cap": 50000,
            "volume_to_liquidity": 1.0,
            "pair_age_days": 4,
            "has_website": True,
            "has_socials": True,
        }
        onchain = {
            "_source_status": {
                "rugcheck": {"status": "error", "detail": "upstream unavailable", "confidence": 0.0},
                "helius_holders": {"status": "ok", "detail": "fallback holders", "confidence": 0.8},
            },
            "rugcheck_rugged": None,
            "rugcheck_score": None,
            "mint_authority": None,
            "freeze_authority": None,
            "top1_pct": 12,
            "top10_pct": 44,
            "holder_count": 320,
            "unique_buyers": None,
            "unique_sellers": None,
            "buyer_seller_ratio": None,
            "suspicious_dump_wallets": None,
            "coordinated_buy_clusters": None,
            "whale_sell_dominance_pct": None,
            "token_age_days": None,
            "token_age_confidence": 0.0,
            "deployer_token_count": None,
            "deployer_confidence": 0.0,
            "deployer_funded_by": None,
            "deployer_funded_by_type": "unknown",
        }

        risk = scorer.calculate_score("solana", market, onchain, {})

        self.assertNotIn("Token is not flagged as rugged", risk["green_flags"])
        security_checks = risk["categories"]["security"]["checks"]
        honeypot_check = next(check for check in security_checks if check["name"] == "Not a honeypot/rug")
        self.assertIn("unavailable", honeypot_check["detail"].lower())

        deployer_checks = risk["categories"]["deployer"]["checks"]
        safety_verdict = next(check for check in deployer_checks if check["name"] == "Safety verdict")
        self.assertEqual(safety_verdict["detail"], "RugCheck unavailable")

    def test_ambiguous_github_match_gets_no_github_points(self):
        market = {
            "_pair_found": True,
            "_source_status": {
                "dexscreener": {"status": "ok", "detail": "Pair found", "confidence": 1.0}
            },
            "liquidity_usd": 10000,
            "market_cap": 80000,
            "volume_to_liquidity": 2.0,
            "pair_age_days": 10,
            "has_website": True,
            "has_socials": True,
        }
        social = {
            "github_found": False,
            "github_stars": 900,
            "github_active": False,
            "github_confidence": 0.42,
            "_source_status": {
                "github": {"status": "ambiguous", "detail": "Ticker matched unrelated repo", "confidence": 0.42}
            },
        }

        risk = scorer.calculate_score("base", market, {}, social)

        github_check = next(check for check in risk["categories"]["social"]["checks"] if check["name"] == "GitHub repo")
        self.assertEqual(github_check["score"], 0)
        self.assertEqual(github_check["detail"], "Ambiguous match")

    def test_market_source_error_is_not_treated_as_missing_pair(self):
        market = {
            "_pair_found": False,
            "_source_status": {
                "dexscreener": {"status": "error", "detail": "timeout", "confidence": 0.0}
            },
            "has_website": False,
            "has_socials": False,
        }

        risk = scorer.calculate_score("base", market, {}, {})

        self.assertGreater(risk["categories"]["liquidity"]["score"], 0)
        self.assertNotIn("Token has no DEX listing on the selected chain", risk["red_flags"])


if __name__ == "__main__":
    unittest.main()
