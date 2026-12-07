/**
 * @fileoverview Translation system for POS Next with offline support.
 *
 * This module provides:
 * - Vue plugin for global `__()` translation function
 * - IndexedDB-backed caching via translationCache
 * - Stale-while-revalidate loading strategy
 * - Reactive version counter for component re-renders
 *
 * Usage:
 * ```ts
 * // In templates (via Vue plugin)
 * {{ __('Hello') }}
 *
 * // In scripts
 * import { __ } from '@/utils/translation'
 * const msg = __('Hello')
 *
 * // With placeholders
 * __('Hello {0}', { 0: 'World' })
 * ```
 *
 * @module translation
 */
import { createResource } from "frappe-ui"
import { App, ref } from "vue"
import { call } from "./apiWrapper"
import { translationCache } from "./offline/translationCache"
import { logger } from "./logger"

const log = logger.create("Translation")

/** Translation dictionary type: source string → translated string */
type Messages = Record<string, string>

// Extend Window interface with translation globals
declare global {
  interface Window {
    /** Global translation function */
    __: typeof translate
    /** Current translation dictionary */
    translatedMessages?: Messages
    /** Language switcher function */
    $changeLanguage?: typeof changeLanguage
  }
}

/**
 * Reactive counter that increments when translations change.
 * Watch this to trigger re-renders when language changes.
 * Debounced to avoid multiple remounts during stale-while-revalidate
 * (cache hit + network refresh can fire applyMessages 2-3 times rapidly).
 */
export const translationVersion = ref(0)
let _versionDebounce: ReturnType<typeof setTimeout> | null = null

/** Default locale when none is configured */
const FALLBACK_LOCALE = "en"

/** Options for locale loading behavior */
type LoadOptions = {
  /** Try cached translations first before network */
  preferCache?: boolean
  /** Force network fetch even if cache is fresh */
  forceNetwork?: boolean
}

/**
 * Vue plugin that installs translation helpers globally.
 * Adds `__` to component instances and window object.
 *
 * @param app - Vue application instance
 * @example
 * // In main.ts
 * import translationPlugin from '@/utils/translation'
 * app.use(translationPlugin)
 */
export default function translationPlugin(app: App) {
  app.config.globalProperties.__ = translate
  window.__ = translate
  window.$changeLanguage = changeLanguage
  init()
}

/**
 * Resolves a translation for the provided key.
 * Supports indexed placeholders and contextual translations.
 *
 * @param msg - Source string to translate
 * @param replace - Indexed placeholder values (e.g., {0}, {1})
 * @param ctx - Optional context for disambiguation
 * @returns Translated string, or original if no translation found
 *
 * @example
 * // Simple translation
 * __('Save')  // → "حفظ" (in Arabic)
 *
 * // With placeholders
 * __('Hello {0}', { 0: 'Ahmed' })  // → "مرحبا Ahmed"
 *
 * // With context (for same source with different meanings)
 * __('Save', null, 'button')  // Uses key "Save:button"
 */
export function translate(msg: string, replace?: Record<string, string>, ctx?: string | null): string {
  // Track translationVersion reactively so templates update in-place without unmounting <router-view>
  void translationVersion.value
  if (msg === null || msg === undefined) {
    return ""
  }
  msg = String(msg)
  const messages = window.translatedMessages || {}
  const key = ctx ? `${msg}:${ctx}` : msg
  let translated = messages[key] || messages[msg] || msg

  // Override legacy invoice terminology with sales terminology in Spanish
  if (translated === "Historial de Facturas") {
    translated = "Historial de Ventas"
  } else if (translated === "Devolver Factura") {
    translated = "Devolver Venta"
  } else if (translated === "Facturas Fuera de Línea" || translated === "Facturas fuera de línea") {
    translated = "Ventas fuera de línea"
  } else if (translated === "Quotation saved successfully. Do you want to print the quotation?") {
    translated = "Cotización guardada exitosamente. ¿Desea imprimir la cotización?"
  } else if (translated === "Pre-sale saved successfully. Do you want to print the pre-ticket?") {
    translated = "Pre-venta guardada exitosamente. ¿Desea imprimir el pre-ticket?"
  } else if (translated === "Print Quotation") {
    translated = "Imprimir Cotización"
  } else if (
    msg === "Print Ticket (Thermal)" ||
    translated === "Print Ticket (Thermal)" ||
    translated === "Imprimir Ticket (Térmico)"
  ) {
    translated = "Imprimir Ticket"
  } else if (
    msg === "Print PDF (Letter Size)" ||
    translated === "Print PDF (Letter Size)" ||
    translated === "Imprimir Nota de Venta (Media Carta)" ||
    translated === "Imprimir PDF (Hoja Carta)"
  ) {
    translated = "Imprimir Nota de Venta PDF"
  } else if (translated.startsWith("Quick amounts for")) {
    translated = translated.replace("Quick amounts for", "Cobro rápido para")
  } else if (translated === "Exact amount only") {
    translated = "Solo monto exacto"
  } else if (translated === "Cobrar Monto Exacto") {
    translated = "Cobrar Monto Exacto"
  } else if (msg === "Checkout" || translated === "Cobrar") {
    translated = "Vender / Cobrar"
  } else if (msg === "Discount:" || translated === "Discount:") {
    translated = "Descuento:"
  } else if (msg === "Paid Amount:" || translated === "Paid Amount:") {
    translated = "Monto Pagado:"
  } else if (msg === "Customer:" || translated === "Customer:") {
    translated = "Cliente:"
  } else if (msg === "Date:" || translated === "Date:") {
    translated = "Fecha:"
  } else if (msg === "Net Total:" || translated === "Net Total:") {
    translated = "Total Neto:"
  } else if (msg === "Grand Total:" || translated === "Grand Total:" || translated === "Gran total:") {
    translated = "Total General:"
  } else if (msg === "Grand Total" || translated === "Grand Total" || translated === "Gran total") {
    translated = "Total General"
  } else if (msg === "Customer Credit:" || translated === "Customer Credit:") {
    translated = "Crédito del Cliente:"
  } else if (msg === "Outstanding:" || translated === "Outstanding:") {
    translated = "Saldo Pendiente:"
  } else if (msg === "Return Against:" || translated === "Return Against:") {
    translated = "Devolución contra:"
  } else if (msg === "Taxes:" || translated === "Taxes:") {
    translated = "Impuestos:"
  } else if (msg === "All ({0})" || translated === "All ({0})") {
    translated = "Todos ({0})"
  } else if (msg === "Partially Paid ({0})" || translated === "Partially Paid ({0})") {
    translated = "Pago Parcial ({0})"
  } else if (msg === "Unpaid ({0})" || translated === "Unpaid ({0})") {
    translated = "Sin Pagar ({0})"
  } else if (msg === "Overdue ({0})" || translated === "Overdue ({0})") {
    translated = "Vencidas ({0})"
  } else if (msg === "Add Payment" || translated === "Add Payment") {
    translated = "Registrar Pago"
  } else if (msg === "+ Add Payment" || translated === "+ Add Payment") {
    translated = "+ Registrar Pago"
  } else if (msg === "{0} paid" || translated === "{0} paid") {
    translated = "{0} pagado"
  } else if (msg === "{0} invoices" || translated === "{0} invoices") {
    translated = "{0} ventas"
  } else if (msg === "Outstanding" || translated === "Excepcional" || translated === "Outstanding") {
    translated = "Saldo Pendiente"
  } else if (msg === "Total Outstanding" || translated === "Total Excepcional") {
    translated = "Total Saldo Pendiente"
  } else if (msg === "Signing Out..." || translated === "Cerrando sesión...") {
    translated = "Saliendo..."
  } else if (msg === "Sign Out?" && translated === "Sign Out?") {
    translated = "¿Cerrar Sesión?"
  } else if (msg === "Sign Out" && translated === "Sign Out") {
    translated = "Cerrar Sesión"
  } else if (msg === "Select Item Variant" && translated === "Select Item Variant") {
    translated = "Seleccionar Variante"
  } else if (msg === "Choose a variant of this item:" && translated === "Choose a variant of this item:") {
    translated = "Seleccione una variante de este producto:"
  } else if (msg === "Select Unit of Measure" && translated === "Select Unit of Measure") {
    translated = "Seleccionar Unidad de Medida"
  } else if (msg === "Add to Cart" || translated === "Añadir a la Cesta") {
    translated = "Agregar al Carrito"
  } else if (msg === "This combination is not available" && translated === "This combination is not available") {
    translated = "Esta combinación no está disponible"
  } else if (msg === "Loading options..." && translated === "Loading options...") {
    translated = "Cargando opciones..."
  } else if (msg === "1 item" && translated === "1 item") {
    translated = "1 artículo"
  } else if (msg === "{0} items" && translated === "{0} items") {
    translated = "{0} artículos"
  } else if (msg === "Print EOD Report" && translated === "Print EOD Report") {
    translated = "Imprimir Reporte de Cierre"
  } else if (msg === "EOD report pending print" && translated === "EOD report pending print") {
    translated = "Reporte de cierre pendiente de impresión"
  } else if (msg === "EOD report did not print. Use the Reprint button to retry." && translated === "EOD report did not print. Use the Reprint button to retry.") {
    translated = "No se pudo imprimir automáticamente con QZ Tray. Use Imprimir Reporte de Cierre para imprimir desde el navegador."
  } else if (msg === "EOD report did not print. Please check QZ Tray and retry." && translated === "EOD report did not print. Please check QZ Tray and retry.") {
    translated = "No se pudo imprimir el reporte de cierre. Verifique su impresora e intente nuevamente."
  } else if (msg === "EOD report printed successfully" && translated === "EOD report printed successfully") {
    translated = "Reporte de cierre enviado a impresión"
  } else if (msg === "Shift closed successfully" && translated === "Shift closed successfully") {
    translated = "Turno cerrado con éxito"
  } else if (msg === "Group" && (translated === "Agrupar" || translated === "Group")) {
    translated = "Grupo"
  } else if (msg === "Create Return" && translated === "Create Return") {
    translated = "Crear Devolución"
  }

  // Handle any label ending with colon whose base word is translated
  if (translated === msg && msg.endsWith(":")) {
    const base = msg.slice(0, -1)
    if (messages[base]) {
      translated = messages[base] + ":"
    }
  }

  if (replace) {
    translated = translated.replace(/{(\d+)}/g, (_, n) => replace[n] ?? _)
  }

  return translated
}

/** Alias for translate function */
export const __ = translate

/**
 * Determines the preferred locale for the current session.
 * Priority: Frappe boot config → localStorage → fallback ("en")
 * @returns Lowercase locale code
 */
const getLocale = (): string => {
  if (typeof window === "undefined") return FALLBACK_LOCALE

  return (
    (window as any)?.frappe?.boot?.lang?.toLowerCase() ||
    window.localStorage?.getItem("pos_next_language")?.toLowerCase() ||
    FALLBACK_LOCALE
  )
}

function isGuestSession(): boolean {
  if (typeof document === "undefined") return false
  const cookies = new URLSearchParams(document.cookie.split("; ").join("&"))
  const userId = cookies.get("user_id")
  return !userId || userId === "Guest"
}

/**
 * Initializes translations on app startup or after login.
 * Uses stale-while-revalidate: shows cached immediately, refreshes in background.
 */
export async function initTranslations() {
  const locale = getLocale()
  const loaded = await loadLocale(locale, { preferCache: true })
  if (!loaded && !isGuestSession()) fallbackFetch(locale)
}

async function init() {
  await initTranslations()
}

/**
 * Applies new translations and triggers reactivity update.
 * @param messages - New translation dictionary
 */
function applyMessages(messages: Messages) {
  window.translatedMessages = messages
  // Debounce: coalesce rapid calls (cache hit + network refresh)
  // into a single version bump to avoid multiple component remounts
  if (_versionDebounce) clearTimeout(_versionDebounce)
  _versionDebounce = setTimeout(() => {
    translationVersion.value++
    _versionDebounce = null
  }, 100)
}

/**
 * Fetches translations from Frappe API.
 * @returns Translation dictionary or null on failure
 */
async function requestTranslations() {
  const messages = await call("pos_next.api.localization.get_app_translations", {})
  return (messages as Messages) || null
}

/**
 * Loads translations for a locale using cache-first strategy.
 *
 * Flow:
 * 1. If preferCache: apply cached translations immediately (fast initial render)
 * 2. If cache is stale or forceNetwork: fetch fresh from API
 * 3. Update cache and re-apply if new translations received
 *
 * @param locale - Target locale code
 * @param options - Loading behavior options
 * @returns True if translations were successfully applied
 */
async function loadLocale(locale: string, options: LoadOptions = {}) {
  const { preferCache = false, forceNetwork = false } = options
  const target = locale || FALLBACK_LOCALE
  let appliedFromCache = false

  if (preferCache) {
    const cached = await translationCache.get(target)
    if (cached?.messages) {
      applyMessages(cached.messages)
      appliedFromCache = true

      if (isGuestSession()) {
        return true
      }

      if (!translationCache.isStale(cached.timestamp) && !forceNetwork) {
        // Stale-While-Revalidate: revalidate in background to capture server updates
        translationCache
          .getFresh(target, () => requestTranslations(), { force: true })
          .then((entry) => {
            if (entry?.messages) applyMessages(entry.messages)
          })
          .catch((err) => log.warn("Background translation revalidation failed", err))
        return true
      }
    }
  }

  if (isGuestSession()) {
    return appliedFromCache
  }

  const entry = await translationCache.getFresh(target, () => requestTranslations(), {
    force: forceNetwork,
  })

  if (entry?.messages) {
    applyMessages(entry.messages)
    return true
  }

  return appliedFromCache
}

/**
 * Fallback translation loader using frappe-ui's createResource.
 * Used when direct API calls fail (e.g., CORS issues, auth problems).
 * @param locale - Locale code for logging
 */
function fallbackFetch(locale?: string) {
  createResource({
    url: "pos_next.api.localization.get_app_translations",
    method: "GET",
    cache: "translations",
    auto: true,
    transform: (messages: Messages) => applyMessages(messages),
    onError: () => log.warn(`Failed to load translations for ${locale || FALLBACK_LOCALE}`),
  })
}

/**
 * Public API to switch the application language.
 * Persists to cache and triggers UI re-render.
 *
 * @param locale - Target locale code (e.g., "ar", "en")
 * @returns Promise that resolves when translations are loaded
 *
 * @example
 * await changeLanguage('ar')
 */
export async function changeLanguage(locale: string): Promise<void> {
  const success = await loadLocale(locale, { preferCache: true, forceNetwork: true })
  if (!success) fallbackFetch(locale)
}
