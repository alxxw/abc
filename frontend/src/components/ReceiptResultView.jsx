import React, { useState } from 'react';

export default function ReceiptResultView({ result, onViewReceipt }) {
  const [showRaw, setShowRaw] = useState(false);

  if (!result) return null;

  const lineItems = Array.isArray(result.line_items) ? result.line_items : [];
  const hasStorageReceipt = Boolean(result.receipt_url || result.receipt_path);

  return (
    <div className="receipt-result-card">
      <div className="receipt-result-header">
        <div className="receipt-total-badge">
          <span className="badge-label">{result.merchant || 'Receipt Total'}</span>
          <strong className="badge-value">
            ${Number(result.monthly_total || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
          </strong>
        </div>
        <div className="receipt-meta-badges">
          {result.date && (
            <span className={`receipt-date-pill ${result.date_detected ? 'detected' : 'fallback'}`}>
              📅 {result.date} {result.date_detected ? '(Receipt Date)' : '(Today)'}
            </span>
          )}
          {result.imported_rows > 0 && (
            <span className="receipt-imported-pill">
              ✓ {result.imported_rows} item{result.imported_rows !== 1 ? 's' : ''} imported
            </span>
          )}
          {hasStorageReceipt && (
            <span className="receipt-stored-pill" title="Saved to Supabase Storage bucket 'receipts'">
              ☁️ Saved to Storage
            </span>
          )}
        </div>
      </div>

      {hasStorageReceipt && (
        <div className="receipt-storage-action-row">
          <button
            type="button"
            className="view-receipt-action-btn"
            onClick={() =>
              onViewReceipt &&
              onViewReceipt({
                url: result.receipt_url,
                path: result.receipt_path,
                merchant: result.merchant,
                date: result.date,
                amount: result.monthly_total,
              })
            }
          >
            🔍 View Uploaded Receipt Image
          </button>
        </div>
      )}

      {result.notes && (
        <div className="receipt-notes-box">
          <span className="receipt-notes-title">AI Summary:</span> {result.notes}
        </div>
      )}

      {lineItems.length > 0 && (
        <div className="receipt-items-list">
          <div className="receipt-items-heading">Extracted Items ({lineItems.length})</div>
          <div className="receipt-items-table">
            {lineItems.map((item, idx) => {
              const desc = item.description || item.item || item.name || 'Receipt Item';
              const rawAmt = item.amount !== undefined ? item.amount : (item.total_price !== undefined ? item.total_price : item.price);
              const amount = Number(rawAmt || 0);
              const isDiscount = amount < 0;
              return (
                <div key={idx} className="receipt-item-row">
                  <div className="receipt-item-info">
                    <span className="receipt-item-desc">{desc}</span>
                    <span className="receipt-item-cat">{item.category || 'General'}</span>
                  </div>
                  <div className={`receipt-item-price ${isDiscount ? 'discount' : ''}`}>
                    {isDiscount ? '-' : ''}${Math.abs(amount).toFixed(2)}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      <div className="receipt-raw-toggle">
        <button
          type="button"
          className="ghost text-btn"
          onClick={() => setShowRaw(!showRaw)}
        >
          {showRaw ? 'Hide raw JSON ▲' : 'View raw JSON ▼'}
        </button>
        {showRaw && (
          <pre className="receipt-raw-pre">
            {JSON.stringify(result, null, 2)}
          </pre>
        )}
      </div>
    </div>
  );
}
