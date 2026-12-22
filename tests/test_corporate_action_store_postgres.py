"""The stored corporate-action reports against a real Postgres."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from quant_signal.infrastructure.db.models import CorporateActionReportRow
from quant_signal.infrastructure.db.repository import PostgresQuantRepository

DATABASE_URL = os.environ.get("QUANT_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="QUANT_TEST_DATABASE_URL not set")


async def test_report_round_trip_keeps_the_first_copy():
    engine = create_async_engine(DATABASE_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    source = "test_reports"
    payload = {"stat": "OK", "data": [["114年01月02日", "2330", "台積電", "1,000.00"]]}
    try:
        async with sessions() as session:
            repository = PostgresQuantRepository(session)
            assert await repository.load_corporate_action_report(source, 2025) is None
            await repository.save_corporate_action_report(source, 2025, payload)
            await repository.save_corporate_action_report(source, 2025, {"stat": "OK"})
        async with sessions() as session:
            repository = PostgresQuantRepository(session)
            assert await repository.load_corporate_action_report(source, 2025) == payload
    finally:
        async with sessions() as session:
            await session.execute(
                delete(CorporateActionReportRow).where(CorporateActionReportRow.source == source)
            )
            await session.commit()
        await engine.dispose()
