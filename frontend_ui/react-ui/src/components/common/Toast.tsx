/**
 * Toast Notification Component
 * Displays success/error messages
 */
import React, { useEffect } from 'react';
import './Toast.css';

interface ToastProps {
  message: { type: 'success' | 'error'; text: string } | null;
  onClose: () => void;
  duration?: number;
}

export const Toast: React.FC<ToastProps> = ({ message, onClose, duration = 5000 }) => {
  useEffect(() => {
    if (message) {
      const timer = setTimeout(() => {
        onClose();
      }, duration);
      return () => clearTimeout(timer);
    }
  }, [message, duration, onClose]);

  if (!message) return null;

  return (
    <div className={`toast toast-${message.type}`}>
      <span className="toast-message">{message.text}</span>
      <button className="toast-close" onClick={onClose} aria-label="Close">
        ×
      </button>
    </div>
  );
};

