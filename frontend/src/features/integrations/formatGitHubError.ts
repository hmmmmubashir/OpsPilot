import { ApiClientError } from "@/types/api";

export function formatGitHubIntegrationError(error: Error): string {
  if (!(error instanceof ApiClientError)) {
    return error.message;
  }

  switch (error.code) {
    case "github_installation_revoked":
      return "This GitHub App installation has been revoked or uninstalled on GitHub. Reconnect GitHub to restore access.";
    case "github_installation_suspended":
      return "This GitHub App installation is suspended on GitHub. Unsuspend it in GitHub settings, then click Refresh.";
    case "github_insufficient_permissions":
      return "GitHub denied access due to insufficient permissions. Ensure Contents (Read-only) and Metadata (Read-only) are granted.";
    case "github_primary_rate_limit":
    case "github_secondary_rate_limit":
      return "GitHub API rate limit reached. Wait a moment before retrying repository discovery.";
    case "github_network_error":
    case "github_upstream_server_error":
      return "Unable to reach GitHub right now. Check connectivity and try again.";
    case "github_not_configured":
      return error.message;
    default:
      return error.message;
  }
}
