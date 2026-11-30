#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# ==============================================================================
# ĐỒ ÁN LTM14 - LƯU TRỮ BẢNG XẾP HẠNG BỀN VỮNG BẰNG SQLITE3
# Nhóm thực hiện : Nhóm 06 (Cổng TCP/UDP: 9006)
# Người viết     : Trương Công Quảng Đại (M06)
# Tệp mã nguồn   : leaderboard_store.py
# Lệnh kiểm tra  : python -m unittest tests.test_engine -v
# ==============================================================================
"""Persistent all-time leaderboard backed by SQLite3."""
import sqlite3
import time


class LeaderboardStore:
    def __init__(self, db_path: str = "leaderboard.db"):
        self.db_path = db_path
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS leaderboard (
                name TEXT PRIMARY KEY,
                best_score INTEGER NOT NULL DEFAULT 0,
                total_kills INTEGER NOT NULL DEFAULT 0,
                total_foods INTEGER NOT NULL DEFAULT 0,
                games_played INTEGER NOT NULL DEFAULT 0,
                updated_at REAL NOT NULL
            )
            """
        )
        self.conn.commit()

    def record_result(self, name: str, score: int, kills: int = 0, foods: int = 0) -> None:
        if not name:
            return
        now = time.time()
        self.conn.execute(
            """
            INSERT INTO leaderboard (name, best_score, total_kills, total_foods, games_played, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(name) DO UPDATE SET
                best_score = MAX(leaderboard.best_score, excluded.best_score),
                total_kills = leaderboard.total_kills + excluded.total_kills,
                total_foods = leaderboard.total_foods + excluded.total_foods,
                games_played = leaderboard.games_played + 1,
                updated_at = excluded.updated_at
            """,
            (name, max(0, int(score)), max(0, int(kills)), max(0, int(foods)), now),
        )
        self.conn.commit()

    def top(self, limit: int = 10) -> list[dict]:
        cur = self.conn.execute(
            """
            SELECT name, best_score, total_kills, total_foods, games_played
            FROM leaderboard
            ORDER BY best_score DESC, total_kills DESC, name ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        )
        return [
            {
                "name": row[0],
                "best_score": row[1],
                "total_kills": row[2],
                "total_foods": row[3],
                "games_played": row[4],
            }
            for row in cur.fetchall()
        ]

    def close(self) -> None:
        self.conn.close()
