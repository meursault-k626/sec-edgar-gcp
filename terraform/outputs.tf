output "gcp_wif_provider" {
  value = module.cicd.wif_provider_name
}

output "gcp_cd_sa" {
  value = module.cicd.cd_service_account_email
}