import React, { useState, useEffect } from 'react';

export default function ReceiptViewerModal({ receipt, onClose, token }) {
  const [imageUrl, setImageUrl] = useState(receipt?.url || null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [zoom, setZoom] = useState(1);
  const [rotation, setRotation] = useState(0);

  useEffect(() => {
    if (!receipt) {
      setImageUrl(null);
      setError(null);
      return;
    }

    setZoom(1);
    setRotation(0);
    setError(null);

    // If signed URL is already passed, use it directly
    if (receipt.url) {
      setImageUrl(receipt.url);
      return;
    }

    // Otherwise, fetch signed URL from API if path is present
    if (receipt.path || receipt.receipt_path) {
      const storagePath = receipt.path || receipt.receipt_path;
      setLoading(true);

      const headers = token ? { Authorization: `Bearer ${token}` } : {};
      fetch(`/api/receipt/url?path=${encodeURIComponent(storagePath)}`, { headers })
        .then(async (res) => {
          if (!res.ok) {
            const errData = await res.json().catch(() => ({}));
            throw new Error(errData.detail || 'Failed to fetch receipt image URL');
          }
          return res.json();
        })
        .then((data) => {
          if (data.url) {
            setImageUrl(data.url);
          } else {
            throw new Error('No URL returned from server');
          }
        })
        .catch((err) => {
          console.error('Error loading receipt URL:', err);
          setError(err.message || 'Unable to load receipt image');
        })
        .finally(() => {
          setLoading(false);
        });
    } else {
      setError('No receipt file path available for this transaction.');
    }
  }, [receipt, token]);

  // Handle ESC key to close
  useEffect(() => {
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  if (!receipt) return null;

  const handleZoomIn = () => setZoom((prev) => Math.min(prev + 0.25, 3));
  const handleZoomOut = () => setZoom((prev) => Math.max(prev - 0.25, 0.5));
  const handleReset = () => {
    setZoom(1);
    setRotation(0);
  };
  const handleRotate = () => setRotation((prev) => (prev + 90) % 360);

  const merchant = receipt.merchant || 'Receipt';
  const date = receipt.date;
  const amount = receipt.amount !== undefined ? Number(receipt.amount) : null;

  return (
    <div className="modal-backdrop receipt-viewer-backdrop" onClick={onClose}>
      <div className="modal-dialog receipt-viewer-dialog" onClick={(e) => e.stopPropagation()}>
        {/* Header */}
        <div className="modal-header receipt-viewer-header">
          <div className="receipt-viewer-title-info">
            <span className="receipt-icon">🧾</span>
            <div>
              <h3>{merchant}</h3>
              <div className="receipt-viewer-submeta">
                {date && <span>📅 {date}</span>}
                {amount !== null && (
                  <strong className="receipt-modal-amount">
                    ${amount.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
                  </strong>
                )}
                {receipt.category && <span className="category-pill">{receipt.category}</span>}
              </div>
            </div>
          </div>

          <div className="receipt-viewer-header-actions">
            {imageUrl && (
              <a
                href={imageUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="ghost sm-btn icon-btn"
                title="Open original image in new tab"
              >
                ↗ Open Full
              </a>
            )}
            <button
              type="button"
              className="modal-close"
              onClick={onClose}
              aria-label="Close"
            >
              ×
            </button>
          </div>
        </div>

        {/* Toolbar */}
        <div className="receipt-viewer-toolbar">
          <div className="toolbar-btn-group">
            <button
              type="button"
              className="ghost sm-btn"
              onClick={handleZoomIn}
              disabled={loading || !!error || zoom >= 3}
              title="Zoom In"
            >
              🔍 +
            </button>
            <button
              type="button"
              className="ghost sm-btn"
              onClick={handleZoomOut}
              disabled={loading || !!error || zoom <= 0.5}
              title="Zoom Out"
            >
              🔍 -
            </button>
            <button
              type="button"
              className="ghost sm-btn"
              onClick={handleReset}
              disabled={loading || !!error || (zoom === 1 && rotation === 0)}
              title="Reset View"
            >
              1:1 Reset
            </button>
            <button
              type="button"
              className="ghost sm-btn"
              onClick={handleRotate}
              disabled={loading || !!error}
              title="Rotate 90 degrees"
            >
              ↻ Rotate
            </button>
          </div>

          <span className="zoom-indicator">
            {Math.round(zoom * 100)}%{rotation !== 0 ? ` (${rotation}°)` : ''}
          </span>
        </div>

        {/* Content / Image Area */}
        <div className="receipt-viewer-viewport">
          {loading && (
            <div className="receipt-viewer-loading">
              <div className="loading-spinner"></div>
              <p>Loading receipt from Supabase Storage…</p>
            </div>
          )}

          {error && !loading && (
            <div className="receipt-viewer-error">
              <span>⚠️</span>
              <p>{error}</p>
              <span className="error-hint">
                Make sure the <code>receipts</code> bucket exists in Supabase Storage and your API key has read permissions.
              </span>
            </div>
          )}

          {imageUrl && !loading && !error && (
            <div className="receipt-image-stage">
              <img
                src={imageUrl}
                alt={`Receipt for ${merchant}`}
                className="receipt-viewer-img"
                style={{
                  transform: `scale(${zoom}) rotate(${rotation}deg)`,
                  transition: 'transform 0.15s ease-out',
                }}
              />
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="receipt-viewer-footer">
          <span className="storage-badge">
            📁 Bucket: <code>receipts</code>
            {(receipt.path || receipt.receipt_path) && (
              <span className="file-path-badge">
                /{receipt.path || receipt.receipt_path}
              </span>
            )}
          </span>
          <button type="button" className="primary-btn sm-btn" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    </div>
  );
}
