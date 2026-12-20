-- The old logger recorded user-supplied text on misses and in refusal messages.
-- Apply the same policy to old rows, and to writes from older Workers during rollout.
CREATE TRIGGER api_calls_privacy AFTER INSERT ON api_calls
WHEN instr(NEW.action, '?') > 0 OR (NEW.error IS NOT NULL AND NEW.error != ('HTTP ' || NEW.status))
BEGIN
  UPDATE api_calls
  SET action = CASE WHEN instr(action, '?') = 0 THEN action
                    WHEN via = 'mcp' THEN 'Unknown tool' ELSE 'Unknown endpoint' END,
      error = CASE WHEN status >= 400 THEN 'HTTP ' || status END
  WHERE id = NEW.id;
END;

UPDATE api_calls
SET action = CASE WHEN instr(action, '?') = 0 THEN action
                  WHEN via = 'mcp' THEN 'Unknown tool' ELSE 'Unknown endpoint' END,
    error = CASE WHEN status >= 400 THEN 'HTTP ' || status END
WHERE instr(action, '?') > 0 OR error IS NOT NULL;
