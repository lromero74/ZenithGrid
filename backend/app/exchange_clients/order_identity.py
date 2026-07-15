"""Shared validation for caller-supplied exchange order identities."""


CLIENT_ORDER_ID_CHARACTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._:-"
)


def validate_client_order_id(client_order_id: str) -> str:
    if (
        not isinstance(client_order_id, str)
        or not 1 <= len(client_order_id) <= 128
        or any(character not in CLIENT_ORDER_ID_CHARACTERS for character in client_order_id)
    ):
        raise ValueError("client_order_id must be 1-128 bounded ASCII identifier characters")
    return client_order_id
