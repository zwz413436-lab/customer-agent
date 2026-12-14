WITH inbound AS (
  SELECT e.*, e.rowid AS sort_rowid, trim(e.email_time) AS stamp
    FROM emails e WHERE e.conversation_id = ? AND e.direction = '收'
), legacy_parts AS (
  SELECT *, substr(stamp, 6) AS month_day,
         CASE WHEN instr(stamp, ' ') > 0 THEN trim(substr(stamp, instr(stamp, ' ') + 1))
              ELSE '00:00:00' END AS clock_time
    FROM inbound
)
SELECT * FROM legacy_parts
ORDER BY CASE
  WHEN stamp GLOB '[0-9][0-9][0-9][0-9]/*/*' THEN julianday(printf(
    '%04d-%02d-%02d %02d%s+08:00',
    CAST(substr(stamp, 1, 4) AS INTEGER),
    CAST(month_day AS INTEGER),
    CAST(substr(month_day, instr(month_day, '/') + 1) AS INTEGER),
    CAST(clock_time AS INTEGER),
    substr(clock_time, instr(clock_time, ':'))
  ))
  WHEN length(stamp) = 10 THEN julianday(stamp || ' 00:00:00+08:00')
  WHEN instr(substr(stamp, 11), '+') = 0 AND instr(substr(stamp, 11), '-') = 0
       AND upper(substr(stamp, -1)) <> 'Z' THEN julianday(stamp || '+08:00')
  ELSE julianday(stamp)
END DESC, sort_rowid DESC
LIMIT 1
