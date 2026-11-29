import React, { useState, useRef, useEffect, useLayoutEffect, useId } from 'react';
import { createPortal } from 'react-dom';
import { HelpCircle, X } from 'lucide-react';

/**
 * Portal-based info/help popover button (`?`) that works smoothly on desktop
 * (hover + click pin) and mobile (tap open, tap outside or close button to dismiss)
 * without ever being clipped by modal scroll containers.
 */
export default function HelpTip({ doc, label }) {
  const [open, setOpen] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [coords, setCoords] = useState(null);
  const triggerRef = useRef(null);
  const cardRef = useRef(null);
  const leaveTimer = useRef(null);
  const tipId = useId();

  const clearLeave = () => {
    if (leaveTimer.current) {
      clearTimeout(leaveTimer.current);
      leaveTimer.current = null;
    }
  };

  useEffect(() => () => clearLeave(), []);

  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = e => {
      if (triggerRef.current?.contains(e.target) || cardRef.current?.contains(e.target)) return;
      setOpen(false);
      setPinned(false);
    };
    const onKeyDown = e => {
      if (e.key === 'Escape') {
        setOpen(false);
        setPinned(false);
      }
    };
    const onScrollOrResize = () => {
      if (!pinned) {
        setOpen(false);
      } else if (triggerRef.current) {
        // Recompute position on scroll/resize when pinned
        const r = triggerRef.current.getBoundingClientRect();
        if (r.bottom < 0 || r.top > window.innerHeight) {
          setOpen(false);
          setPinned(false);
        } else {
          setCoords(prev => (prev ? { ...prev, tick: (prev.tick || 0) + 1 } : null));
        }
      }
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    document.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', onScrollOrResize, true);
    window.addEventListener('resize', onScrollOrResize);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown, true);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', onScrollOrResize, true);
      window.removeEventListener('resize', onScrollOrResize);
    };
  }, [open, pinned]);

  useLayoutEffect(() => {
    if (!open || !triggerRef.current) return;
    const rect = triggerRef.current.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const margin = 12;
    const cardW = Math.min(320, vw - margin * 2);
    const estH = cardRef.current?.offsetHeight || 180;

    let left = rect.left + rect.width / 2 - cardW / 2;
    left = Math.max(margin, Math.min(vw - cardW - margin, left));

    const spaceBelow = vh - rect.bottom - margin;
    const spaceAbove = rect.top - margin;
    let top;
    let placement = 'bottom';
    if (spaceBelow >= estH || spaceBelow >= spaceAbove) {
      top = Math.min(vh - estH - margin, rect.bottom + 8);
      placement = 'bottom';
    } else {
      top = Math.max(margin, rect.top - estH - 8);
      placement = 'top';
    }
    setCoords({ top, left, width: cardW, placement });
  }, [open, coords?.tick]);

  if (!doc) return null;

  const titleText = doc.title || label || '参数说明';

  return (
    <span className="help-tip-wrap">
      <button
        ref={triggerRef}
        type="button"
        className={`help-tip-btn ${open ? 'active' : ''}`}
        aria-label={`${titleText} 说明`}
        aria-expanded={open}
        aria-controls={open ? tipId : undefined}
        onClick={e => {
          e.preventDefault();
          e.stopPropagation();
          clearLeave();
          setOpen(prev => {
            const next = !prev || !pinned;
            setPinned(next);
            return next;
          });
        }}
        onMouseEnter={() => {
          if (typeof window !== 'undefined' && window.matchMedia?.('(hover: hover)').matches) {
            clearLeave();
            setOpen(true);
          }
        }}
        onMouseLeave={() => {
          if (!pinned) {
            clearLeave();
            leaveTimer.current = setTimeout(() => setOpen(false), 160);
          }
        }}
      >
        <HelpCircle size={14} />
      </button>
      {open && typeof document !== 'undefined' && createPortal(
        <div
          ref={cardRef}
          id={tipId}
          role="tooltip"
          className="help-tip-card"
          style={
            coords
              ? { top: `${coords.top}px`, left: `${coords.left}px`, width: `${coords.width}px` }
              : { visibility: 'hidden', top: 0, left: 0 }
          }
          onMouseEnter={() => clearLeave()}
          onMouseLeave={() => {
            if (!pinned) {
              clearLeave();
              leaveTimer.current = setTimeout(() => setOpen(false), 140);
            }
          }}
          onClick={e => e.stopPropagation()}
        >
          <div className="help-tip-head">
            <strong>{titleText}</strong>
            <button
              type="button"
              className="help-tip-close"
              aria-label="关闭说明"
              onClick={e => {
                e.preventDefault();
                e.stopPropagation();
                setOpen(false);
                setPinned(false);
              }}
            >
              <X size={13} />
            </button>
          </div>
          {doc.what && (
            <p className="help-tip-row">
              <span className="help-tip-tag">作用</span>
              <span>{doc.what}</span>
            </p>
          )}
          {doc.impact && (
            <p className="help-tip-row">
              <span className="help-tip-tag">影响</span>
              <span>{doc.impact}</span>
            </p>
          )}
          {doc.recommend && (
            <p className="help-tip-row help-tip-rec">
              <span className="help-tip-tag">推荐</span>
              <span>{doc.recommend}</span>
            </p>
          )}
        </div>,
        document.body,
      )}
    </span>
  );
}
