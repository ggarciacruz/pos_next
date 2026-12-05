/**
 * Bootstrap Store
 *
 * Provides optimized initial data loading by fetching all startup data
 * in a single API call instead of multiple sequential calls.
 *
 * Usage:
 * 1. Call bootstrapStore.loadInitialData() early in app initialization
 * 2. Other stores can check bootstrapStore for preloaded data before making their own API calls
 *
 * Performance improvement: ~300-500ms faster initial load
 */

import { call } from "@/utils/apiWrapper";
import { logger } from "@/utils/logger";
import { syncServerClock } from "@/utils/serverClock";
import { defineStore } from "pinia";
import { ref } from "vue";

const log = logger.create("Bootstrap");

export function syncSuiteBootContext(bootData) {
	if (typeof window === "undefined" || !bootData) return;
	const resolvedUser = bootData.user || window.session_user;
	if (!resolvedUser || resolvedUser === "Guest") return;
	window.session_user = resolvedUser;
	const spaBoot = {
		user: resolvedUser,
		roles: Array.isArray(bootData.roles) ? bootData.roles : [],
		installed_apps: Array.isArray(bootData.installed_apps) ? bootData.installed_apps : [],
	};
	window.wms_spa_boot = spaBoot;
	try {
		localStorage.setItem("wms_session_user", resolvedUser);
		if (spaBoot.roles.length > 0) {
			localStorage.setItem("wms_user_roles", JSON.stringify(spaBoot.roles));
		}
	} catch {}
	window.dispatchEvent(new CustomEvent("wms-boot-context-ready", { detail: spaBoot }));
}

export function clearSuiteBootContext() {
	if (typeof window === "undefined") return;
	window.session_user = "Guest";
	delete window.wms_spa_boot;
	try {
		localStorage.removeItem("wms_session_user");
		localStorage.removeItem("wms_user_roles");
	} catch {}
}

export const useBootstrapStore = defineStore("bootstrap", () => {
	// State
	const loaded = ref(false);
	const loading = ref(false);
	const data = ref(null);
	const error = ref(null);

	/**
	 * Load all initial data in a single API call
	 * @returns {Promise<Object|null>} Bootstrap data or null on error
	 */
	async function loadInitialData() {
		if (loaded.value) {
			log.debug("Bootstrap data already loaded");
			return data.value;
		}

		if (loading.value) {
			log.debug("Bootstrap already loading, waiting...");
			// Wait for existing load to complete
			await new Promise((resolve) => {
				const checkLoaded = setInterval(() => {
					if (!loading.value) {
						clearInterval(checkLoaded);
						resolve();
					}
				}, 50);
			});
			return data.value;
		}

		loading.value = true;
		error.value = null;

		try {
			log.info("Loading bootstrap data...");
			const result = await call("pos_next.api.bootstrap.get_initial_data", {});

			if (result?.success) {
				data.value = result;
				syncServerClock(result);
				loaded.value = true;
				syncSuiteBootContext(result);
				log.success("Bootstrap data loaded", {
					hasShift: !!result.shift,
					locale: result.locale,
				});
				return result;
			} else {
				throw new Error("Bootstrap API returned unsuccessful response");
			}
		} catch (err) {
			log.error("Failed to load bootstrap data", err);
			error.value = err.message || "Failed to load initial data";
			return null;
		} finally {
			loading.value = false;
		}
	}

	/**
	 * Get preloaded locale or null if not available
	 */
	function getPreloadedLocale() {
		return data.value?.locale || null;
	}

	/**
	 * Get preloaded site name
	 */
	function getSiteName() {
		return data.value?.site_name || null;
	}

	/**
	 * Get preloaded shift data or null if not available
	 */
	function getPreloadedShift() {
		return data.value?.shift || null;
	}

	/**
	 * Get preloaded shift payload (shift + pos_profile + company + server_now) or null
	 */
	function getPreloadedShiftPayload() {
		return data.value?.shift_payload || null;
	}

	/**
	 * Keep cached bootstrap shift payload synchronized after shift open/close
	 */
	function syncShiftPayload(payload) {
		if (!data.value) return;

		if (payload && payload.pos_opening_shift) {
			const newProfileName =
				payload.pos_profile?.name || payload.pos_opening_shift?.pos_profile || null;
			const prevProfileName = data.value.pos_profile?.name || null;

			data.value.shift_payload = payload;
			data.value.shift = {
				name: payload.pos_opening_shift.name,
				pos_profile: newProfileName,
				period_start_date: payload.pos_opening_shift.period_start_date,
				status: payload.pos_opening_shift.status || "Open",
			};

			if (!prevProfileName || prevProfileName !== newProfileName) {
				data.value.pos_profile = payload.pos_profile || null;
				data.value.pos_settings = null;
				data.value.payment_methods = [];
				data.value.item_groups_hierarchy = [];
			}
		} else {
			data.value.shift_payload = null;
			data.value.shift = null;
		}
	}

	/**
	 * Get preloaded POS profile data or null if not available
	 */
	function getPreloadedPOSProfile() {
		return data.value?.pos_profile || null;
	}

	/**
	 * Get preloaded POS settings or null if not available
	 */
	function getPreloadedPOSSettings() {
		return data.value?.pos_settings || null;
	}

	/**
	 * Get preloaded payment methods or empty array if not available
	 */
	function getPreloadedPaymentMethods() {
		return data.value?.payment_methods || [];
	}

	/**
	 * Get preloaded precision settings or defaults if not available
	 * Settings from Date and Number Format section in System Settings
	 * @returns {{ currency: number, float: number, rounding_method: string, number_format: string }}
	 */
	function getPreloadedPrecision() {
		return (
			data.value?.precision || {
				currency: 2,
				float: 3,
				rounding_method: null,
				number_format: null,
			}
		);
	}

	/**
	 * Check if bootstrap data is available
	 */
	function hasBootstrapData() {
		return loaded.value && data.value !== null;
	}

	/**
	 * Reset bootstrap state (useful for logout/login cycles)
	 */
	function reset() {
		loaded.value = false;
		loading.value = false;
		data.value = null;
		error.value = null;
	}

	function canCheckout() {
		return data.value?.can_checkout !== false;
	}

	function hasMultipleProfiles() {
		return (data.value?.accessible_profiles_count || 0) > 1;
	}

	return {
		// State
		loaded,
		loading,
		data,
		error,

		// Actions
		loadInitialData,
		getPreloadedLocale,
		getPreloadedShift,
		getPreloadedShiftPayload,
		syncShiftPayload,
		getPreloadedPOSProfile,
		getPreloadedPOSSettings,
		getPreloadedPaymentMethods,
		getPreloadedPrecision,
		hasBootstrapData,
		reset,
		getSiteName,
		canCheckout,
		hasMultipleProfiles,
	};
});
