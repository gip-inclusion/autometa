"""Le seul endroit où les tests disent « connecté en tant que »."""


def signed_in(email: str) -> dict:
    """Les arguments d'une requête faite au nom de cette personne."""
    return {"headers": {"X-Forwarded-Email": email}}
