import { useShift, shiftState, applyShiftPayload } from "@/composables/useShift";
import { DEFAULT_CURRENCY } from "@/utils/currency";
import {
	formatServerDateTimeShort,
	formatServerDateTimeWithDay,
	formatServerTimeHM,
} from "@/utils/serverClock";
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { useBootstrapStore } from "./bootstrap";

export const usePOSShiftStore = defineStore("posShift", () => {
	// Use the existing shift composable
	const { currentProfile, currentShift, hasOpenShift, checkOpeningShift } = useShift();

	// Additional shift state
	const currentTime = ref("");
	const currentDateTime = ref("");
	const currentDateTimeWithDay = ref("");
	const shiftDuration = ref("");
	const shiftTimerPaused = ref(false);

	// Computed
	const profileName = computed(() => currentProfile.value?.name);
	const profileCurrency = computed(() => currentProfile.value?.currency || DEFAULT_CURRENCY);
	const profileWarehouse = computed(() => currentProfile.value?.warehouse);
	const profileCompany = computed(() => currentProfile.value?.company);
	const profileCustomer = computed(() => currentProfile.value?.customer);
	const autoPrintEnabled = computed(() => currentProfile.value?.print_receipt_on_order_complete);
	const writeOffAccount = computed(() => currentProfile.value?.write_off_account);
	const writeOffCostCenter = computed(() => currentProfile.value?.write_off_cost_center);
	const writeOffLimit = computed(() => currentProfile.value?.write_off_limit || 0);

	// Actions
	function updateShiftDuration() {
		if (!hasOpenShift.value || !currentShift.value?.period_start_date) {
			shiftDuration.value = "";
			return;
		}

		// Freeze the counter when closing dialog is open
		if (shiftTimerPaused.value) return;

		// Elapsed = initial elapsed (server_now - shift_start, computed at fetch time)
		//         + time since we received the data (local clock only)
		// This avoids timezone mismatch between server and browser.
		const { _initialElapsedMs, _receivedAt } = shiftState.value;
		const diff = _initialElapsedMs + (Date.now() - (_receivedAt || Date.now()));
		if (diff < 0) {
			shiftDuration.value = "";
			return;
		}

		const days = Math.floor(diff / (1000 * 60 * 60 * 24));
		const hours = Math.floor((diff % (1000 * 60 * 60 * 24)) / (1000 * 60 * 60));
		const minutes = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));

		const pad = (num) => String(num).padStart(2, '0');

		if (days > 0) {
			shiftDuration.value = `${days}d ${hours}h ${pad(minutes)}m`;
		} else {
			shiftDuration.value = `${hours}h ${pad(minutes)}m`;
		}
	}

	function updateCurrentTime() {
		currentTime.value = formatServerTimeHM();
		currentDateTime.value = formatServerDateTimeShort();
		currentDateTimeWithDay.value = formatServerDateTimeWithDay();
	}

	function startTimers() {
		// Update both immediately
		updateCurrentTime();
		updateShiftDuration();

		// Then update every second
		const intervalId = setInterval(() => {
			updateCurrentTime();
			updateShiftDuration();
		}, 1000);

		return intervalId;
	}

	async function checkShift() {
		if (hasOpenShift.value && currentShift.value?.name && currentProfile.value?.name) {
			return true;
		}

		// OPTIMIZATION: Reuse preloaded shift_payload from bootstrapStore to avoid duplicate API call
		try {
			const bootstrapStore = useBootstrapStore();
			if (bootstrapStore.loading || (!bootstrapStore.loaded && !bootstrapStore.error)) {
				await bootstrapStore.loadInitialData();
			}
			if (bootstrapStore.loaded && bootstrapStore.data && "shift_payload" in bootstrapStore.data) {
				applyShiftPayload(bootstrapStore.data.shift_payload);
				return hasOpenShift.value;
			}
		} catch {
			// Fallback to direct checkOpeningShift call
		}

		await checkOpeningShift.fetch();
		return hasOpenShift.value;
	}

	return {
		// State
		currentProfile,
		currentShift,
		hasOpenShift,
		currentTime,
		currentDateTime,
		currentDateTimeWithDay,
		shiftDuration,
		shiftTimerPaused,

		// Computed
		profileName,
		profileCurrency,
		profileWarehouse,
		profileCompany,
		profileCustomer,
		autoPrintEnabled,
		writeOffAccount,
		writeOffCostCenter,
		writeOffLimit,

		// Actions
		updateShiftDuration,
		updateCurrentTime,
		startTimers,
		checkShift,
		checkOpeningShift,
	};
});
