import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import main


@pytest.mark.asyncio
async def test_revoke_awaits_close_single():
    ws = MagicMock()
    ws.close = AsyncMock()
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("r1", ws)}
    main.room_websockets["r1"] = {ws}
    n = await main.revoke_ws_connections_for_member("m1", "r1")
    assert n == 1
    ws.close.assert_awaited_once_with(code=4403)
    assert "m1" not in main.member_connections
    assert ws not in main.room_websockets.get("r1", set())


@pytest.mark.asyncio
async def test_revoke_multiple_connections():
    ws1, ws2 = MagicMock(), MagicMock()
    ws1.close = AsyncMock()
    ws2.close = AsyncMock()
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("r1", ws1), ("r1", ws2)}
    main.room_websockets["r1"] = {ws1, ws2}
    n = await main.revoke_ws_connections_for_member("m1", "r1")
    assert n == 2
    ws1.close.assert_awaited_once()
    ws2.close.assert_awaited_once()
    assert "m1" not in main.member_connections


@pytest.mark.asyncio
async def test_revoke_partial_failure():
    ws1, ws2 = MagicMock(), MagicMock()
    ws1.close = AsyncMock(side_effect=RuntimeError("boom"))
    ws2.close = AsyncMock()
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("r1", ws1), ("r1", ws2)}
    main.room_websockets["r1"] = {ws1, ws2}
    n = await main.revoke_ws_connections_for_member("m1", "r1")
    assert n == 2
    ws2.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_revoke_room_isolation():
    ws_a, ws_b = MagicMock(), MagicMock()
    ws_a.close = AsyncMock()
    ws_b.close = AsyncMock()
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("rA", ws_a), ("rB", ws_b)}
    main.room_websockets["rA"] = {ws_a}
    main.room_websockets["rB"] = {ws_b}
    n = await main.revoke_ws_connections_for_member("m1", "rA")
    assert n == 1
    ws_a.close.assert_awaited_once()
    ws_b.close.assert_not_called()
    assert ws_b in main.room_websockets.get("rB", set())


@pytest.mark.asyncio
async def test_revoke_already_closed():
    ws = MagicMock()
    ws.close = AsyncMock(side_effect=RuntimeError("already closed"))
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("r1", ws)}
    main.room_websockets["r1"] = {ws}
    n = await main.revoke_ws_connections_for_member("m1", "r1")
    assert n == 1
    assert "m1" not in main.member_connections


@pytest.mark.asyncio
async def test_revoke_concurrent():
    ws = MagicMock()
    ws.close = AsyncMock()
    main.member_connections.clear()
    main.room_websockets.clear()
    main.member_connections["m1"] = {("r1", ws)}
    main.room_websockets["r1"] = {ws}
    await asyncio.gather(
        main.revoke_ws_connections_for_member("m1", "r1"),
        main.revoke_ws_connections_for_member("m1", "r1"),
    )
    assert "m1" not in main.member_connections