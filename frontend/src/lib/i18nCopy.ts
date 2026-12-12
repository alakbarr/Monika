import { useSyncExternalStore } from 'react';

export type LocaleCode = 'id' | 'en';

const LOCALE_STORAGE_KEY = 'monika_locale';
type Listener = () => void;

const listeners = new Set<Listener>();

function readInitialLocale(): LocaleCode {
  if (typeof window === 'undefined') return 'id';
  try {
    const raw = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    return raw === 'en' ? 'en' : 'id';
  } catch {
    return 'id';
  }
}

let currentLocale: LocaleCode = readInitialLocale();

export function getSavedLocale(): LocaleCode {
  return currentLocale;
}

export function setSavedLocale(locale: LocaleCode): void {
  currentLocale = locale === 'en' ? 'en' : 'id';
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(LOCALE_STORAGE_KEY, currentLocale);
    } catch {
      // storage blocked
    }
  }
  for (const listener of listeners) {
    listener();
  }
}

function subscribeLocale(listener: Listener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useLocale(): [LocaleCode, (next: LocaleCode) => void] {
  const locale = useSyncExternalStore(subscribeLocale, getSavedLocale, getSavedLocale);
  return [locale, setSavedLocale];
}

export const COPY = {
  id: {
    onboardingBadge: 'SETUP MONIKA',
    onboardingTitle: 'Siapkan Monika',
    onboardingSubtitle: 'Ikuti 4 langkah singkat. Mode aman Paper Trading selalu aktif secara default.',
    skipToDashboard: 'Lewati ke Dashboard',
    finishAndStart: 'Mulai Monika',
    upgradeCardTitle: 'Upgrade Trial → Full (PostgreSQL 16)',
    upgradeCardDesc: 'Migrasikan data SQLite ke PostgreSQL 16 + pgvector secara atomik tanpa kehilangan riwayat.',
    upgradePreviewBtn: 'Cek Dry-Run',
    upgradeRunBtn: 'Upgrade Sekarang',
    step1Tab: '1. Kunci AI',
    step1Title: 'Kunci AI',
    step1Desc: 'Masukkan 1 API Key Gemini agar Monika bisa menganalisis pasar.',
    step1OpenStudio: 'Buka Google AI Studio',
    step1SaveBtn: 'Tes & Simpan',
    step2Tab: '2. MetaTrader 5',
    step2Title: 'MetaTrader 5',
    step2Desc: 'Hubungkan akun MT5 untuk data pasar & eksekusi.',
    step2ProbeBtn: 'Tes & Pasang EA Watchdog',
    step2InstallEaBtn: 'Pasang EA Watchdog',
    step2SimBtn: 'Lanjut Mode Simulasi',
    step3Tab: '3. HP & VPS',
    step3Title: 'HP Android & VPS',
    step3Desc: 'Scan QR dari HP Android atau sambungkan VPS 24/7.',
    step3GenQrBtn: 'Buat QR Pairing',
    step3ConnectVpsBtn: 'Hubungkan ke VPS',
    step3CopyUriBtn: 'Salin URI',
    step4Tab: '4. Profil & Tools',
    step4Title: 'Profil & Tools',
    step4Desc: 'Pilih batas risiko Anda. Tools tambahan bisa diisi nanti.',
    step4SaveBtn: 'Simpan Profil Risiko',
    step4TgBtn: 'Tes & Simpan Telegram',
    tourSkip: 'Lewati Tur',
    tourNext: 'Lanjut',
    tourDone: 'Selesai',
    nodeAddBtn: 'Tambah Node / VPS',
    nodeSyncBtn: 'Sync ke VPS',
    nodeSetupBtn: 'Setup Hub',
    qrWelcomeTitle: 'Hubungkan ke Monika',
    qrWelcomeDesc: 'Scan kode QR dari aplikasi Monika PC atau tempel URI pairing untuk mulai memantau.',
    qrWelcomeScanBtn: 'Scan QR Pairing',
    mobileTabs: {
      cockpit: 'Cockpit',
      positions: 'Positions',
      chat: 'Chat AI',
      risk: 'Risk',
      control: 'Control',
    },
    mobileSlideKillLabel: 'Geser penuh untuk Emergency Kill',
    mobileKillDone: 'EMERGENCY HALT AKTIF — Semua order dihentikan.',
    mobileBiometricLocked: 'Sesi terkunci otomatis setelah tidak aktif >5 menit.',
    mobileBiometricUnlockBtn: 'Buka Kunci Biometrik',
    bootTitle: 'Menyiapkan Engine Lokal Monika',
    bootSubtitle: 'Menyalakan database dan mesin trading di PC Anda secara aman…',
    bootStepDb: '1. Database Lokal',
    bootStepEngine: '2. Monika Trading Engine',
    bootStepBridge: '3. Sinkronisasi Dashboard',
    bootRetryBtn: 'Coba Lagi',
    bootLogsBtn: 'Buka Folder Log',
    bootRemoteBtn: 'Hubungkan ke VPS (Mode Remote)',
    qrCancelBtn: 'Batal Scan',
    qrOpenSettingsBtn: 'Buka Pengaturan Kamera',
  },
  en: {
    onboardingBadge: 'MONIKA SETUP',
    onboardingTitle: 'Set Up Monika',
    onboardingSubtitle: 'Complete 4 short steps. Safe Paper Trading remains enabled by default.',
    skipToDashboard: 'Skip to Dashboard',
    finishAndStart: 'Launch Monika',
    upgradeCardTitle: 'Upgrade Trial → Full (PostgreSQL 16)',
    upgradeCardDesc: 'Atomically migrate SQLite history into PostgreSQL 16 + pgvector without data loss.',
    upgradePreviewBtn: 'Preview Dry-Run',
    upgradeRunBtn: 'Upgrade Now',
    step1Tab: '1. AI Key',
    step1Title: 'AI Brain Key',
    step1Desc: 'Enter 1 Gemini API Key so Monika can analyze markets.',
    step1OpenStudio: 'Open Google AI Studio',
    step1SaveBtn: 'Test & Save',
    step2Tab: '2. MetaTrader 5',
    step2Title: 'MetaTrader 5',
    step2Desc: 'Connect your MT5 account for market data & execution.',
    step2ProbeBtn: 'Test & Install EA Watchdog',
    step2InstallEaBtn: 'Install EA Watchdog',
    step2SimBtn: 'Continue Simulation Mode',
    step3Tab: '3. Phone & VPS',
    step3Title: 'Android & VPS',
    step3Desc: 'Scan QR from your Android phone or connect a 24/7 VPS.',
    step3GenQrBtn: 'Generate Pairing QR',
    step3ConnectVpsBtn: 'Connect to VPS',
    step3CopyUriBtn: 'Copy URI',
    step4Tab: '4. Profile & Tools',
    step4Title: 'Profile & Tools',
    step4Desc: 'Choose your risk limit. Optional tools can be added later.',
    step4SaveBtn: 'Save Risk Profile',
    step4TgBtn: 'Test & Save Telegram',
    tourSkip: 'Skip Tour',
    tourNext: 'Next',
    tourDone: 'Finish',
    nodeAddBtn: 'Add Node / VPS',
    nodeSyncBtn: 'Sync to VPS',
    nodeSetupBtn: 'Setup Hub',
    qrWelcomeTitle: 'Connect to Monika',
    qrWelcomeDesc: 'Scan the QR code from your desktop Monika app or paste a pairing URI to begin.',
    qrWelcomeScanBtn: 'Scan Pairing QR',
    mobileTabs: {
      cockpit: 'Cockpit',
      positions: 'Positions',
      chat: 'Chat AI',
      risk: 'Risk',
      control: 'Control',
    },
    mobileSlideKillLabel: 'Slide fully to trigger Emergency Kill',
    mobileKillDone: 'EMERGENCY HALT ENGAGED — All trading halted.',
    mobileBiometricLocked: 'Session auto-locked after >5 minutes in background.',
    mobileBiometricUnlockBtn: 'Unlock with Biometrics',
    bootTitle: 'Starting Monika Local Engine',
    bootSubtitle: 'Initializing local database and trading runtime safely…',
    bootStepDb: '1. Local Database',
    bootStepEngine: '2. Monika Trading Engine',
    bootStepBridge: '3. Dashboard Sync',
    bootRetryBtn: 'Retry Startup',
    bootLogsBtn: 'Open Logs Folder',
    bootRemoteBtn: 'Connect to VPS (Remote Mode)',
    qrCancelBtn: 'Cancel Scan',
    qrOpenSettingsBtn: 'Open Camera Settings',
  },
} as const;
