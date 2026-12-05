/**
 * Synchronized server clock and America/La_Paz (UTC-4) date/time formatters.
 * Ensures UI timestamps and shift dates follow System Settings.time_zone
 * regardless of the cashier's local browser timezone or locale.
 */

const DEFAULT_TIME_ZONE = "America/La_Paz";
const DEFAULT_INTL_LOCALE = "es-BO";

let _offsetMs = 0;
let _timeZone = DEFAULT_TIME_ZONE;
let _userFullName = "";

function isValidTimeZone(tz) {
	if (!tz || typeof tz !== "string") return false;
	try {
		Intl.DateTimeFormat(DEFAULT_INTL_LOCALE, { timeZone: tz });
		return true;
	} catch {
		return false;
	}
}

export function syncServerClock(payload) {
	if (!payload || typeof payload !== "object") return;

	if (payload.server_epoch_ms !== undefined && payload.server_epoch_ms !== null) {
		const epochMs = Number(payload.server_epoch_ms);
		if (Number.isFinite(epochMs) && epochMs > 0) {
			_offsetMs = epochMs - Date.now();
		}
	}

	if (isValidTimeZone(payload.system_time_zone)) {
		_timeZone = payload.system_time_zone;
	}

	if (typeof payload.user_full_name === "string" && payload.user_full_name.trim()) {
		_userFullName = payload.user_full_name.trim();
	}
}

export function getServerNowDate() {
	return new Date(Date.now() + _offsetMs);
}

export function getSystemTimeZone() {
	return _timeZone || DEFAULT_TIME_ZONE;
}

export function getServerUserFullName() {
	return _userFullName;
}

export function getTzParts(dateObj = getServerNowDate(), timeZone = getSystemTimeZone()) {
	const safeDate = dateObj instanceof Date && !Number.isNaN(dateObj.getTime()) ? dateObj : new Date();
	const tz = isValidTimeZone(timeZone) ? timeZone : DEFAULT_TIME_ZONE;

	const formatter = new Intl.DateTimeFormat(DEFAULT_INTL_LOCALE, {
		timeZone: tz,
		weekday: "long",
		year: "numeric",
		month: "2-digit",
		day: "2-digit",
		hour: "2-digit",
		minute: "2-digit",
		second: "2-digit",
		hourCycle: "h23",
	});

	const parts = {};
	for (const part of formatter.formatToParts(safeDate)) {
		if (part.type !== "literal") {
			parts[part.type] = part.value;
		}
	}

	const weekdayRaw = parts.weekday || "";
	const weekdayCap = weekdayRaw ? weekdayRaw.charAt(0).toUpperCase() + weekdayRaw.slice(1) : "";

	return {
		weekdayCap,
		day: String(parts.day || "").padStart(2, "0"),
		month: String(parts.month || "").padStart(2, "0"),
		year: String(parts.year || ""),
		hour: String(parts.hour || "").padStart(2, "0"),
		minute: String(parts.minute || "").padStart(2, "0"),
		second: String(parts.second || "").padStart(2, "0"),
	};
}

export function formatServerTimeHM(dateObj = getServerNowDate()) {
	const p = getTzParts(dateObj);
	return `${p.hour}:${p.minute}`;
}

export function formatServerDateTimeShort(dateObj = getServerNowDate()) {
	const p = getTzParts(dateObj);
	return `${p.day}-${p.month}-${p.year} · ${p.hour}:${p.minute}`;
}

export function formatServerDateTimeWithDay(dateObj = getServerNowDate()) {
	const p = getTzParts(dateObj);
	const prefix = p.weekdayCap ? `${p.weekdayCap} ` : "";
	return `${prefix}${p.day}-${p.month}-${p.year} · ${p.hour}:${p.minute}`;
}

export function getServerTodayISO(dateObj = getServerNowDate()) {
	const p = getTzParts(dateObj);
	return `${p.year}-${p.month}-${p.day}`;
}
