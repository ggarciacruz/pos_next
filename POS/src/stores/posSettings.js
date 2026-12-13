import { createResource } from "frappe-ui";
import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { useBootstrapStore } from "./bootstrap";

export const usePOSSettingsStore = defineStore("posSettings", () => {
	// State
	const settings = ref({
		pos_profile: "",
		enabled: 0,
		// Wallet & Loyalty Settings
		enable_loyalty_program: 0,
		default_loyalty_program: "",
		wallet_account: "",
		auto_create_wallet: 1,
		loyalty_to_wallet: 1,
		// General Settings
		max_discount_allowed: 0,
		use_percentage_discount: 0,
		allow_user_to_edit_additional_discount: 0,
		allow_user_to_edit_item_discount: 1, // Allow item-level discounts
		allow_user_to_edit_rate: 0, // Allow rate editing in edit dialog
		enable_promotions: 0, // Enable Promotions menu & offers in POS
		disable_rounded_total: 1, // Disable rounding for accurate totals
		allow_credit_sale: 0,
		allow_customer_credit_payment: 0,
		allow_return: 0,
		allow_cancel_invoice: 0,
		user_can_cancel_invoice: 0,
		allow_write_off_change: 0,
		allow_partial_payment: 0,
		use_exact_amount: 0,
		// Display Settings
		default_card_view: 0,
		display_item_code: 0,
		item_title_display: "Item Name",
		show_customer_balance: 0,
		hide_expected_amount: 0,
		display_discount_percentage: 0,
		display_discount_amount: 0,
		show_variants_as_items: 0,
		// Operations
		enable_shift_management: 1,
		share_open_shift_across_users: 0,
		auto_post_cash_expenses: 0,
		auto_post_cash_differences: 0,
		allow_sales_order: 0,
		allow_quotation: 0,
		quotation_validity_days: 3,
		allow_select_sales_order: 0,
		create_only_sales_order: 0,
		create_payment_on_sales_order: 0,
		allow_delivery_note_on_sales_order: 0,
		allow_return_without_invoice: 0,
		allow_free_batch_return: 0,
		allow_print_draft_invoices: 0,
		// Coverage / Surface UOM Conversion
		enable_coverage_calculator: 0,
		coverage_uom: "",
		coverage_factor_mode: "Multiply",
		lock_coverage_uom_direct_sale: 1,
		// Pricing & Display
		decimal_precision: "2",
		// Customer Settings
		auto_select_default_customer: 0,
		allow_customer_purchase_order: 0,
		allow_duplicate_customer_names: 0,
		fetch_coupon: 0,
		// Printing
		default_print_mode: "Thermal Ticket (80mm)",
		receipt_header_title: "Recibo de Venta",
		invoice_print_format: "",
		sales_order_print_format: "",
		quotation_print_format: "",
		resolved_invoice_print_format: "",
		resolved_sales_order_print_format: "",
		resolved_quotation_print_format: "",
		resolved_invoice_no_letterhead: 0,
		resolved_sales_order_no_letterhead: 0,
		resolved_quotation_no_letterhead: 0,
		enable_siat_fiscal_format: 0,
		allow_print_last_invoice: 0,
		silent_print: 0,
		enable_whatsapp_send: 1,
		// Delivery
		enable_pickup_tracking: 0,
		enable_delivery_dispatch: 0,
		use_delivery_charges: 0,
		auto_set_delivery_charges: 0,
		// Advanced Settings
		use_limit_search: 0,
		search_limit: 1000,
		allow_submissions_in_background_job: 0,
		allow_delete_offline_invoice: 0,
		allow_change_posting_date: 0,
		// Miscellaneous
		input_qty: 0,
		allow_negative_stock: 0,
		low_stock_threshold: 10,
		allow_stock_entry: 0,
		user_can_manage_stock: 0,
		allow_item_management: 0,
		user_can_manage_items: 0,
		cost_price_visibility: "Managers Only",
		user_can_view_cost_price: 0,
		user_can_manage_pos_settings: 0,
		// Sales Persons
		enable_sales_persons: "Disabled",
		// Security
		enable_session_lock: 0,
		session_lock_timeout: 5,
	});

	const isLoading = ref(false);
	const isLoaded = ref(false);

	// Computed - Wallet & Loyalty Settings
	const enableLoyaltyProgram = computed(() => Boolean(settings.value.enable_loyalty_program));
	const defaultLoyaltyProgram = computed(() => settings.value.default_loyalty_program || "");
	const walletAccount = computed(() => settings.value.wallet_account || "");
	const autoCreateWallet = computed(() => Boolean(settings.value.auto_create_wallet));
	const loyaltyToWallet = computed(() => Boolean(settings.value.loyalty_to_wallet));

	// Computed - General Settings
	const isEnabled = computed(() => Boolean(settings.value.enabled));
	const maxDiscountAllowed = computed(
		() => Number.parseFloat(settings.value.max_discount_allowed) || 0
	);
	const usePercentageDiscount = computed(() => Boolean(settings.value.use_percentage_discount));
	const allowAdditionalDiscount = computed(() =>
		Boolean(settings.value.allow_user_to_edit_additional_discount)
	);
	const allowItemDiscount = computed(() =>
		Boolean(settings.value.allow_user_to_edit_item_discount)
	);
	const allowUserToEditRate = computed(() => Boolean(settings.value.allow_user_to_edit_rate));
	const enablePromotions = computed(() => Boolean(settings.value.enable_promotions));
	const disableRoundedTotal = computed(() => Boolean(settings.value.disable_rounded_total));
	const allowCreditSale = computed(() => Boolean(settings.value.allow_credit_sale));
	const allowCustomerCreditPayment = computed(() =>
		Boolean(settings.value.allow_customer_credit_payment)
	);
	const allowReturn = computed(() => Boolean(settings.value.allow_return));
	const allowCancelInvoice = computed(() => Boolean(settings.value.allow_cancel_invoice));
	const canCancelInvoice = computed(
		() =>
			Boolean(settings.value.allow_cancel_invoice) &&
			Boolean(settings.value.user_can_cancel_invoice)
	);
	const allowWriteOffChange = computed(() => Boolean(settings.value.allow_write_off_change));
	const allowPartialPayment = computed(() => Boolean(settings.value.allow_partial_payment));
	const useExactAmount = computed(() => Boolean(settings.value.use_exact_amount));

	// Computed - Display Settings
	const defaultCardView = computed(() => Boolean(settings.value.default_card_view));
	const displayItemCode = computed(() => Boolean(settings.value.display_item_code));
	const itemTitleDisplay = computed(
		() => settings.value.item_title_display || (settings.value.display_item_code ? "Item Code" : "Item Name")
	);
	const showCustomerBalance = computed(() => Boolean(settings.value.show_customer_balance));
	const hideExpectedAmount = computed(() => Boolean(settings.value.hide_expected_amount));
	const displayDiscountPercentage = computed(() =>
		Boolean(settings.value.display_discount_percentage)
	);
	const displayDiscountAmount = computed(() => Boolean(settings.value.display_discount_amount));
	const showVariantsAsItems = computed(() => Boolean(settings.value.show_variants_as_items));

	// Computed - Operations
	const enableShiftManagement = computed(() =>
		settings.value.enable_shift_management === undefined
			? true
			: Boolean(settings.value.enable_shift_management)
	);
	const shareOpenShiftAcrossUsers = computed(() =>
		Boolean(settings.value.share_open_shift_across_users)
	);
	const autoPostCashExpenses = computed(() =>
		Boolean(settings.value.auto_post_cash_expenses)
	);
	const autoPostCashDifferences = computed(() =>
		Boolean(settings.value.auto_post_cash_differences)
	);
	const allowSalesOrder = computed(() => Boolean(settings.value.allow_sales_order));
	const allowQuotation = computed(() => Boolean(settings.value.allow_quotation));
	const quotationValidityDays = computed(() => {
		const days = Number.parseInt(settings.value.quotation_validity_days, 10);
		return Number.isFinite(days) && days > 0 ? days : 3;
	});
	const allowSelectSalesOrder = computed(() => Boolean(settings.value.allow_select_sales_order));
	const createOnlySalesOrder = computed(() => Boolean(settings.value.create_only_sales_order));
	const createPaymentOnSalesOrder = computed(() =>
		Boolean(settings.value.create_payment_on_sales_order)
	);
	const allowDeliveryNoteOnSalesOrder = computed(() =>
		Boolean(settings.value.allow_delivery_note_on_sales_order)
	);
	const enableCoverageCalculator = computed(() =>
		Boolean(settings.value.enable_coverage_calculator)
	);
	const coverageUom = computed(() => (settings.value.coverage_uom || "").trim());
	const coverageFactorMode = computed(
		() => settings.value.coverage_factor_mode || "Multiply"
	);
	const lockCoverageUomDirectSale = computed(() =>
		settings.value.lock_coverage_uom_direct_sale === undefined
			? true
			: Boolean(settings.value.lock_coverage_uom_direct_sale)
	);
	const allowReturnWithoutInvoice = computed(() =>
		Boolean(settings.value.allow_return_without_invoice)
	);
	const allowFreeBatchReturn = computed(() => Boolean(settings.value.allow_free_batch_return));
	const allowPrintDraftInvoices = computed(() =>
		Boolean(settings.value.allow_print_draft_invoices)
	);

	// Computed - Pricing & Display
	const decimalPrecision = computed(
		() => Number.parseInt(settings.value.decimal_precision) || 2
	);

	// Computed - Customer Settings
	const autoSelectDefaultCustomer = computed(() =>
		Boolean(settings.value.auto_select_default_customer)
	);
	const allowCustomerPurchaseOrder = computed(() =>
		Boolean(settings.value.allow_customer_purchase_order)
	);
	const allowDuplicateCustomerNames = computed(() =>
		Boolean(settings.value.allow_duplicate_customer_names)
	);
	const fetchCoupon = computed(() => Boolean(settings.value.fetch_coupon));

	// Computed - Printing
	const defaultPrintMode = computed(
		() => settings.value.default_print_mode || "Thermal Ticket (80mm)"
	);
	const usePdfAsDefaultPrint = computed(
		() => defaultPrintMode.value === "PDF Print Format (Letter)"
	);
	const receiptHeaderTitle = computed(
		() => settings.value.receipt_header_title || "Recibo de Venta"
	);
	const invoicePrintFormat = computed(() => settings.value.invoice_print_format || "");
	const salesOrderPrintFormat = computed(() => settings.value.sales_order_print_format || "");
	const quotationPrintFormat = computed(() => settings.value.quotation_print_format || "");
	const resolvedInvoicePrintFormat = computed(
		() => settings.value.resolved_invoice_print_format || settings.value.invoice_print_format || ""
	);
	const resolvedSalesOrderPrintFormat = computed(
		() =>
			settings.value.resolved_sales_order_print_format ||
			settings.value.sales_order_print_format ||
			""
	);
	const resolvedQuotationPrintFormat = computed(
		() =>
			settings.value.resolved_quotation_print_format ||
			settings.value.quotation_print_format ||
			""
	);

	function getPrintFormatForDoctype(doctype = "Sales Invoice", profilePrintFormat = "") {
		if (doctype === "Quotation") {
			return resolvedQuotationPrintFormat.value || null;
		}
		if (doctype === "Sales Order") {
			return resolvedSalesOrderPrintFormat.value || null;
		}
		if (resolvedInvoicePrintFormat.value) {
			return resolvedInvoicePrintFormat.value;
		}
		const thermalFormats = new Set(["POS Next Receipt", "MDX POS Receipt", "POS Invoice"]);
		if (profilePrintFormat && !thermalFormats.has(profilePrintFormat)) {
			return profilePrintFormat;
		}
		return null;
	}

	function buildLetterPdfUrl(doctype = "Sales Invoice", name = "", profilePrintFormat = "") {
		const format = getPrintFormatForDoctype(doctype, profilePrintFormat);
		let noLetterhead = false;
		if (doctype === "Quotation") {
			noLetterhead = Boolean(settings.value.resolved_quotation_no_letterhead);
		} else if (doctype === "Sales Order") {
			noLetterhead = Boolean(settings.value.resolved_sales_order_no_letterhead);
		} else {
			noLetterhead = Boolean(settings.value.resolved_invoice_no_letterhead);
		}
		let url = `/api/method/frappe.utils.print_format.download_pdf?doctype=${encodeURIComponent(doctype)}&name=${encodeURIComponent(name)}&language=es`;
		if (format) {
			url += `&format=${encodeURIComponent(format)}`;
		}
		if (noLetterhead) {
			url += "&no_letterhead=1";
		}
		return url;
	}
	const enableSiatFiscalFormat = computed(() =>
		Boolean(settings.value.enable_siat_fiscal_format)
	);
	const allowPrintLastInvoice = computed(() => Boolean(settings.value.allow_print_last_invoice));
	const silentPrint = computed(() => Boolean(settings.value.silent_print));
	const enableWhatsappSend = computed(() =>
		settings.value.enable_whatsapp_send === undefined
			? true
			: Boolean(settings.value.enable_whatsapp_send)
	);

	// Computed - Delivery
	const enablePickupTracking = computed(() =>
		Boolean(settings.value.enable_pickup_tracking)
	);
	const enableDeliveryDispatch = computed(() =>
		Boolean(settings.value.enable_delivery_dispatch)
	);
	const useDeliveryCharges = computed(() => Boolean(settings.value.use_delivery_charges));
	const autoSetDeliveryCharges = computed(() =>
		Boolean(settings.value.auto_set_delivery_charges)
	);

	// Computed - Advanced Settings
	const useLimitSearch = computed(() => Boolean(settings.value.use_limit_search));
	const searchLimit = computed(() => Number.parseInt(settings.value.search_limit) || 1000);
	const allowSubmissionsInBackgroundJob = computed(() =>
		Boolean(settings.value.allow_submissions_in_background_job)
	);
	const allowDeleteOfflineInvoice = computed(() =>
		Boolean(settings.value.allow_delete_offline_invoice)
	);
	const allowChangePostingDate = computed(() =>
		Boolean(settings.value.allow_change_posting_date)
	);

	// Computed - Miscellaneous
	const inputQty = computed(() => Boolean(settings.value.input_qty));
	const allowNegativeStock = computed(() => Boolean(settings.value.allow_negative_stock));
	const lowStockThreshold = computed(() => {
		const val = Number.parseInt(settings.value.low_stock_threshold);
		return Number.isNaN(val) || val < 0 ? 10 : val;
	});
	const allowStockEntry = computed(() => Boolean(settings.value.allow_stock_entry));
	const canManageStock = computed(
		() => allowStockEntry.value && Boolean(settings.value.user_can_manage_stock)
	);
	const allowItemManagement = computed(() => Boolean(settings.value.allow_item_management));
	const canManageItems = computed(
		() => allowItemManagement.value && Boolean(settings.value.user_can_manage_items)
	);
	const costPriceVisibility = computed(
		() => settings.value.cost_price_visibility || "Managers Only"
	);
	const canViewCostPrice = computed(() => Boolean(settings.value.user_can_view_cost_price));
	const canManagePOSSettings = computed(() =>
		Boolean(settings.value.user_can_manage_pos_settings)
	);

	// Computed - Sales Persons
	const enableSalesPersons = computed(() => settings.value.enable_sales_persons !== "Disabled");
	const salesPersonsMode = computed(() => settings.value.enable_sales_persons || "Disabled");
	const isSingleSalesPerson = computed(() => settings.value.enable_sales_persons === "Single");
	const isMultipleSalesPersons = computed(
		() => settings.value.enable_sales_persons === "Multiple"
	);

	// Computed - Security
	const enableSessionLock = computed(() => Boolean(settings.value.enable_session_lock));
	const sessionLockTimeout = computed(
		() => Number.parseInt(settings.value.session_lock_timeout) || 5
	);

	// Resource
	const settingsResource = createResource({
		url: "pos_next.pos_next.doctype.pos_settings.pos_settings.get_pos_settings",
		onSuccess(data) {
			if (data) {
				Object.assign(settings.value, data);
				isLoaded.value = true;
			}
			isLoading.value = false;
		},
		onError(error) {
			isLoading.value = false;
		},
	});

	// Actions
	async function loadSettings(posProfile) {
		if (!posProfile) {
			return false;
		}

		isLoading.value = true;
		settings.value.pos_profile = posProfile;

		// OPTIMIZATION: Check if bootstrap has preloaded the settings for this profile
		try {
			const bootstrapStore = useBootstrapStore();
			const preloadedSettings = bootstrapStore.getPreloadedPOSSettings();
			const preloadedProfile = bootstrapStore.getPreloadedPOSProfile();
			if (
				preloadedSettings &&
				Object.keys(preloadedSettings).length > 0 &&
				(!preloadedProfile || preloadedProfile.name === posProfile)
			) {
				Object.assign(settings.value, preloadedSettings);
				isLoaded.value = true;
				isLoading.value = false;
				return true;
			}
		} catch {
			// Bootstrap store may not be available, fall through to API call
		}

		// Fallback to API call
		try {
			await settingsResource.submit({ pos_profile: posProfile });
			return true;
		} catch {
			return false;
		}
	}

	function resetSettings() {
		settings.value = {
			pos_profile: "",
			enabled: 0,
			// Wallet & Loyalty Settings
			enable_loyalty_program: 0,
			default_loyalty_program: "",
			wallet_account: "",
			auto_create_wallet: 1,
			loyalty_to_wallet: 1,
			// General Settings
			max_discount_allowed: 0,
			use_percentage_discount: 0,
			allow_user_to_edit_additional_discount: 0,
			allow_user_to_edit_item_discount: 1,
			allow_user_to_edit_rate: 0,
			enable_promotions: 0,
			disable_rounded_total: 1,
			allow_credit_sale: 0,
			allow_customer_credit_payment: 0,
			allow_return: 0,
			allow_cancel_invoice: 0,
			user_can_cancel_invoice: 0,
			allow_write_off_change: 0,
			allow_partial_payment: 0,
			use_exact_amount: 0,
			default_card_view: 0,
			display_item_code: 0,
			item_title_display: "Item Name",
			show_customer_balance: 0,
			hide_expected_amount: 0,
			display_discount_percentage: 0,
			display_discount_amount: 0,
			show_variants_as_items: 0,
			enable_shift_management: 1,
			allow_sales_order: 0,
			allow_quotation: 0,
			quotation_validity_days: 3,
			allow_select_sales_order: 0,
			create_only_sales_order: 0,
			create_payment_on_sales_order: 0,
			allow_delivery_note_on_sales_order: 0,
			allow_return_without_invoice: 0,
			allow_free_batch_return: 0,
			allow_print_draft_invoices: 0,
			enable_coverage_calculator: 0,
			coverage_uom: "",
			coverage_factor_mode: "Multiply",
			lock_coverage_uom_direct_sale: 1,
			decimal_precision: "2",
			auto_select_default_customer: 0,
			allow_customer_purchase_order: 0,
			allow_duplicate_customer_names: 0,
			fetch_coupon: 0,
			default_print_mode: "Thermal Ticket (80mm)",
			receipt_header_title: "Recibo de Venta",
			invoice_print_format: "",
			sales_order_print_format: "",
			quotation_print_format: "",
			resolved_invoice_print_format: "",
			resolved_sales_order_print_format: "",
			resolved_quotation_print_format: "",
			resolved_invoice_no_letterhead: 0,
			resolved_sales_order_no_letterhead: 0,
			resolved_quotation_no_letterhead: 0,
			enable_siat_fiscal_format: 0,
			allow_print_last_invoice: 0,
			silent_print: 0,
			enable_whatsapp_send: 1,
			enable_pickup_tracking: 0,
			enable_delivery_dispatch: 0,
			use_delivery_charges: 0,
			auto_set_delivery_charges: 0,
			use_limit_search: 0,
			search_limit: 1000,
			allow_submissions_in_background_job: 0,
			allow_delete_offline_invoice: 0,
			allow_change_posting_date: 0,
			input_qty: 0,
			allow_negative_stock: 0,
			low_stock_threshold: 10,
			allow_stock_entry: 0,
			user_can_manage_stock: 0,
			allow_item_management: 0,
			user_can_manage_items: 0,
			cost_price_visibility: "Managers Only",
			user_can_view_cost_price: 0,
			user_can_manage_pos_settings: 0,
			enable_sales_persons: "Disabled",
			// Security
			enable_session_lock: 0,
			session_lock_timeout: 5,
		};
		isLoaded.value = false;
	}

	/**
	 * Validate discount amount against max discount setting
	 * @param {number} discountPercentage - The discount percentage to validate
	 * @returns {boolean} - True if discount is allowed, false otherwise
	 */
	function validateDiscount(discountPercentage) {
		if (!isEnabled.value || maxDiscountAllowed.value === 0) {
			return true; // No restriction if settings disabled or max = 0
		}

		return discountPercentage <= maxDiscountAllowed.value;
	}

	/**
	 * Check if negative stock is allowed
	 * @returns {boolean} - True if negative stock is allowed
	 */
	function isNegativeStockAllowed() {
		return isEnabled.value && Boolean(settings.value.allow_negative_stock);
	}

	/**
	 * Check if stock validation should be enforced
	 * @returns {boolean} - True if stock validation should prevent negative stock
	 */
	function shouldEnforceStockValidation() {
		return isEnabled.value && !Boolean(settings.value.allow_negative_stock);
	}

	/**
	 * Force reload settings from server
	 * This is called when settings are changed in the settings dialog
	 * to ensure all components have the latest settings immediately
	 */
	async function reloadSettings() {
		if (!settings.value.pos_profile) {
			return false;
		}

		isLoading.value = true;

		try {
			// Use submit with pos_profile to ensure proper reload
			await settingsResource.submit({ pos_profile: settings.value.pos_profile });
			return true;
		} catch {
			return false;
		}
	}

	return {
		// State
		settings,
		isLoading,
		isLoaded,

		// Computed - Wallet & Loyalty Settings
		enableLoyaltyProgram,
		defaultLoyaltyProgram,
		walletAccount,
		autoCreateWallet,
		loyaltyToWallet,

		// Computed - General Settings
		isEnabled,
		maxDiscountAllowed,
		usePercentageDiscount,
		allowAdditionalDiscount,
		allowItemDiscount,
		allowUserToEditRate,
		enablePromotions,
		disableRoundedTotal,
		allowCreditSale,
		allowCustomerCreditPayment,
		allowReturn,
		allowCancelInvoice,
		canCancelInvoice,
		allowWriteOffChange,
		allowPartialPayment,
		useExactAmount,

		// Computed - Display Settings
		defaultCardView,
		displayItemCode,
		itemTitleDisplay,
		showCustomerBalance,
		hideExpectedAmount,
		displayDiscountPercentage,
		displayDiscountAmount,
		showVariantsAsItems,

		// Computed - Operations
		enableShiftManagement,
		shareOpenShiftAcrossUsers,
		autoPostCashExpenses,
		autoPostCashDifferences,
		allowSalesOrder,
		allowQuotation,
		quotationValidityDays,
		allowSelectSalesOrder,
		createOnlySalesOrder,
		createPaymentOnSalesOrder,
		allowDeliveryNoteOnSalesOrder,
		enableCoverageCalculator,
		coverageUom,
		coverageFactorMode,
		lockCoverageUomDirectSale,
		allowReturnWithoutInvoice,
		allowFreeBatchReturn,
		allowPrintDraftInvoices,

		// Computed - Pricing & Display
		decimalPrecision,

		// Computed - Customer Settings
		autoSelectDefaultCustomer,
		allowCustomerPurchaseOrder,
		allowDuplicateCustomerNames,
		fetchCoupon,

		// Computed - Printing
		defaultPrintMode,
		usePdfAsDefaultPrint,
		receiptHeaderTitle,
		invoicePrintFormat,
		salesOrderPrintFormat,
		quotationPrintFormat,
		resolvedInvoicePrintFormat,
		resolvedSalesOrderPrintFormat,
		resolvedQuotationPrintFormat,
		getPrintFormatForDoctype,
		buildLetterPdfUrl,
		enableSiatFiscalFormat,
		allowPrintLastInvoice,
		silentPrint,
		enableWhatsappSend,

		// Computed - Delivery
		enablePickupTracking,
		enableDeliveryDispatch,
		useDeliveryCharges,
		autoSetDeliveryCharges,

		// Computed - Advanced Settings
		useLimitSearch,
		searchLimit,
		allowSubmissionsInBackgroundJob,
		allowDeleteOfflineInvoice,
		allowChangePostingDate,

		// Computed - Miscellaneous
		inputQty,
		allowNegativeStock,
		lowStockThreshold,
		allowStockEntry,
		canManageStock,
		allowItemManagement,
		canManageItems,
		costPriceVisibility,
		canViewCostPrice,
		canManagePOSSettings,

		// Computed - Sales Persons
		enableSalesPersons,
		salesPersonsMode,
		isSingleSalesPerson,
		isMultipleSalesPersons,

		// Computed - Security
		enableSessionLock,
		sessionLockTimeout,

		// Actions
		loadSettings,
		reloadSettings,
		resetSettings,
		validateDiscount,
		isNegativeStockAllowed,
		shouldEnforceStockValidation,
	};
});
