import React from 'react'
import { createRoot } from 'react-dom/client'

// Clarity-Designsystem (aus Claude Design gepullt + viewport-fit angepasst)
import './styles/clarity.css'

import App from './App.jsx'

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
)
