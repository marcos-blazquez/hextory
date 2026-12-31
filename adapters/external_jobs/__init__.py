"""Concrete ExternalJobPort providers (DES-0013): GitHub Actions and generic HTTP."""

from adapters.external_jobs.github_actions import GitHubActionsExternalJobs
from adapters.external_jobs.http_job import HttpJobExternalJobs

__all__ = ["GitHubActionsExternalJobs", "HttpJobExternalJobs"]
