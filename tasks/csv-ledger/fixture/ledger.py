"""CSV ledger summarizer."""


def summarize_ledger(csv_text):
    """Return {account: Decimal balance} from CSV text.

    Header: id,account,kind,amount
    kind is one of deposit / withdraw / refund.
    Duplicate ids: only the first row counts.
    Raises ValueError on malformed rows.
    """
    raise NotImplementedError
