-- A table begins on the page only when it fits on it: pandoc's longtable would break anywhere.
-- The room is counted from the lines of its cells, a cell being wrapped at the width of its column.

local LINE = 118 -- the characters of a table's line, all columns together

local function height(row, widths)
  local lines = 1
  for i, cell in ipairs(row.cells) do
    local text = pandoc.utils.stringify(cell.contents)
    lines = math.max(lines, math.ceil(utf8.len(text) / (LINE * (widths[i] or 1))))
  end
  return lines
end

function Table(tbl)
  if not FORMAT:match("latex") then
    return nil
  end
  local widths = {}
  for i, spec in ipairs(tbl.colspecs) do
    widths[i] = type(spec[2]) == "number" and spec[2] > 0 and spec[2] or 1
  end
  local lines = 4 -- the caption, the rules and the head
  for _, body in ipairs(tbl.bodies) do
    for _, row in ipairs(body.body) do
      lines = lines + height(row, widths)
    end
  end
  return { pandoc.RawBlock("latex", "\\Needspace{" .. lines .. "\\baselineskip}"), tbl }
end
