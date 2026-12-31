"""Fictional transfers for the portfolio. No files or network required."""
from app.contracts.graph import FinancialLink
from app.modules.graph.repository import GraphRepository


class DemoGraphRepository(GraphRepository):
    def __init__(self):
        super().__init__(None, None)

    def get_links(self, company_id: str, limit: int) -> tuple[list[FinancialLink], bool]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Graph limit must be between 1 and 100")
        payments = (
            ("U_10101", "U_20202", "480000.00", 12),
            ("U_30303", "U_20202", "315000.00", 7),
            ("U_10101", "U_30303", "94000.00", 2),
        )
        links = [
            FinancialLink(edge_id=f"demo-{index}", payer_id=payer, beneficiary_id=recipient,
                          pay_amount=amount, pay_count=count, record_count=count, source="payments_csv")
            for index, (payer, recipient, amount, count) in enumerate(payments)
            if company_id in (payer, recipient)
        ]
        return links[:limit], len(links) > limit
