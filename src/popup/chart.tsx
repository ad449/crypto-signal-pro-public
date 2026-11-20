import React from 'react';
import { createRoot } from 'react-dom/client';
import ChartPage from './components/ChartPage';

const container = document.getElementById('root')!;
createRoot(container).render(<ChartPage />);
