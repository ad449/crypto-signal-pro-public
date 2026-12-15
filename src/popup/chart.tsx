import React from 'react';
import { createRoot } from 'react-dom/client';

// ChartPage removed — chart view is deprecated
function ChartStub() {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'center',
      height: '100vh', background: '#0a0e17', color: '#8b949e', fontSize: 14 }}>
      Chart view removed. Use TradingView buttons in the signal cards.
    </div>
  );
}

const container = document.getElementById('root')!;
createRoot(container).render(<ChartStub />);
