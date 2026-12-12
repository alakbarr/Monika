import { useEffect, useRef } from 'react';
import { useDashboardStore } from '../store/dashboardStore';
import { NODE_CHANGED_EVENT, nodeRegistry, useNodeRegistry } from '../lib/nodeRegistry';

export const usePolling = (
  quickInterval = 5_000,   // 5s for live data
  fullInterval = 60_000,   // 60s for all data
) => {
  const { fetchQuick, fetchAll, wsConnected } = useDashboardStore();
  const { zeroNodeIdle, bootstrapped } = useNodeRegistry();
  const pausedForBootstrap = zeroNodeIdle || nodeRegistry.isAwaitingNativeBootstrap();
  const mounted = useRef(false);
  const isFetchingQuick = useRef(false);
  const isFetchingFull = useRef(false);

  // Initial load once active node exists and native Keystore/DPAPI bootstrap finished
  useEffect(() => {
    if (pausedForBootstrap) {
      mounted.current = false;
      return;
    }
    if (!mounted.current) {
      mounted.current = true;
      void fetchAll();
    }
  }, [fetchAll, pausedForBootstrap, bootstrapped]);

  // Refetch on atomic node switch
  useEffect(() => {
    const handleNodeChanged = () => {
      if (!nodeRegistry.isZeroNodeIdle() && !nodeRegistry.isAwaitingNativeBootstrap()) {
        void fetchAll();
      }
    };
    window.addEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
    return () => window.removeEventListener(NODE_CHANGED_EVENT, handleNodeChanged);
  }, [fetchAll]);

  // Full refresh (every fullInterval, e.g. 60s)
  useEffect(() => {
    if (pausedForBootstrap) return;
    let timer: ReturnType<typeof setTimeout>;
    let active = true;

    const runFull = async () => {
      if (typeof document !== 'undefined' && document.hidden) {
        timer = setTimeout(runFull, 10_000);
        return;
      }
      if (!isFetchingFull.current) {
        isFetchingFull.current = true;
        try {
          await fetchAll();
        } finally {
          isFetchingFull.current = false;
        }
      }
      if (active) {
        timer = setTimeout(runFull, fullInterval);
      }
    };

    timer = setTimeout(runFull, fullInterval);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [fetchAll, fullInterval, pausedForBootstrap]);

  // Quick refresh (drops to 30s heartbeat when WS connected, 5s when disconnected)
  useEffect(() => {
    if (pausedForBootstrap) return;
    let timer: ReturnType<typeof setTimeout>;
    let active = true;

    const runQuick = async () => {
      if (typeof document !== 'undefined' && document.hidden) {
        timer = setTimeout(runQuick, 10_000);
        return;
      }
      const delay = wsConnected ? 30_000 : quickInterval;
      if (!isFetchingQuick.current) {
        isFetchingQuick.current = true;
        try {
          await fetchQuick();
        } finally {
          isFetchingQuick.current = false;
        }
      }
      if (active) {
        timer = setTimeout(runQuick, delay);
      }
    };

    const initialDelay = wsConnected ? 30_000 : quickInterval;
    timer = setTimeout(runQuick, initialDelay);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [fetchQuick, quickInterval, wsConnected, pausedForBootstrap]);
};
