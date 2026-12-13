resource "google_billing_budget" "side_project_guardrail" {
  billing_account = var.billing_account_id
  display_name    = "SEC EDGAR Side Project ($5/mo)"

  budget_filter {
    projects = ["projects/${var.project_number}"]
  }
  amount {
    specified_amount {
      currency_code = "MYR"
      units         = "35"
    }
  }
  threshold_rules { threshold_percent = 0.5 }
  threshold_rules { threshold_percent = 0.9 }
  threshold_rules { threshold_percent = 1.0 }
}
