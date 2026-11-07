from __future__ import annotations



import math

import os

import re

from datetime import datetime, timezone

from email.utils import parsedate_to_datetime



from redis.asyncio import from_url





class GroqRateLimited(RuntimeError):

    def __init__(self, wait_seconds: int, daily: bool = False) -> None:

        super().__init__("Groq quota temporarily exhausted")

        self.wait_seconds = max(1, wait_seconds)

        self.daily = daily





RESERVE = """

local cooldown = redis.call('PTTL', KEYS[4])

if cooldown > 0 then return cooldown end

local limits = {tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])}

local amount = {1, tonumber(ARGV[4]), 1}

local ttl = {60000, 60000, 86400000}

local wait = 0

for i=1,3 do

  local current = tonumber(redis.call('GET', KEYS[i]) or '0')

  if current + amount[i] > limits[i] then

    wait = math.max(wait, redis.call('PTTL', KEYS[i]))

  end

end

if wait > 0 then return wait end

for i=1,3 do

  local count = redis.call('INCRBY', KEYS[i], amount[i])

  if count == amount[i] then redis.call('PEXPIRE', KEYS[i], ttl[i]) end

end

return 0

"""





def _keys(model: str) -> list[str]:

    namespace = re.sub(r"[^a-zA-Z0-9_-]", "_", model)

    return [f"interviewly:groq:{namespace}:{part}" for part in ("rpm", "tpm", "rpd", "cooldown")]





async def reserve(model: str, prompt: str, max_output_tokens: int) -> None:

    # The upper-bound reservation prevents concurrent workers from oversubscribing TPM.

    import asyncio

    tpm_limit = int(os.environ.get("JD_GROQ_TPM", "8000"))

    estimated_tokens = min(tpm_limit - 100, math.ceil(len(prompt) / 2.5) + min(2500, max_output_tokens))

    client = from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))

    try:

        for _ in range(5):

            wait_ms = await client.eval(

                RESERVE, 4, *_keys(model),

                int(os.environ.get("JD_GROQ_RPM", "20")),

                tpm_limit,

                int(os.environ.get("JD_GROQ_RPD", "500")),

                estimated_tokens,

            )

            if not wait_ms:

                return

            wait_sec = math.ceil(wait_ms / 1000) + 1

            if wait_sec <= 65:

                await asyncio.sleep(wait_sec)

            else:

                raise GroqRateLimited(wait_sec, daily=wait_ms > 60000)

    finally:

        await client.aclose()



async def cooldown(model: str, headers, body: str) -> GroqRateLimited:

    raw = headers.get("retry-after", "")

    try:

        seconds = float(raw)

    except ValueError:

        try:

            seconds = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()

        except (TypeError, ValueError, OverflowError):

            match = re.search(r"try again in\s+([\d.]+)s", body, re.IGNORECASE)

            seconds = float(match.group(1)) if match else 60

    remaining_requests = headers.get("x-ratelimit-remaining-requests")

    daily = ("daily" in body.lower() or "per day" in body.lower() or "rpd" in body.lower()

             or remaining_requests == "0")

    wait_seconds = min(86400, max(1, math.ceil(seconds) + 1))

    if daily:

        reset = headers.get("x-ratelimit-reset-requests", "")

        parts = re.findall(r"(\d+(?:\.\d+)?)([hms])", reset)

        reset_seconds = sum(float(value) * {"h": 3600, "m": 60, "s": 1}[unit] for value, unit in parts)

        wait_seconds = min(86400, max(wait_seconds, math.ceil(reset_seconds) + 1 if parts else 3600))

    client = from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))

    try:

        await client.eval(

            "local remaining = redis.call('PTTL', KEYS[1]); "

            "if remaining < tonumber(ARGV[1]) then "

            "redis.call('SET', KEYS[1], '1', 'PX', ARGV[1]) end; return 1",

            1, _keys(model)[3], wait_seconds * 1000,

        )

    finally:

        await client.aclose()

    return GroqRateLimited(wait_seconds, daily=daily)



async def reconcile(model: str, prompt: str, max_output_tokens: int, usage: dict) -> None:

    actual = usage.get("total_tokens")

    if not isinstance(actual, int):

        return

    reserved = math.ceil(len(prompt) / 2.5) + max_output_tokens

    difference = actual - reserved

    client = from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))

    try:

        await client.eval(

            "local current = redis.call('GET', KEYS[1]); "

            "if not current then return 0 end; "

            "local updated = math.max(0, tonumber(current) + tonumber(ARGV[1])); "

            "redis.call('SET', KEYS[1], updated, 'KEEPTTL'); return updated",

            1, _keys(model)[1], difference,

        )

    finally:

        await client.aclose()