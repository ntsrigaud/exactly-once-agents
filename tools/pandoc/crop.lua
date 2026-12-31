-- A picture that shows a part of its file: `![caption](file.png){crop="x y width height"}`, with the
-- left and the upper edge of the part and its size, in pixels. So a screenshot is kept once, and
-- each document shows what it needs of it.
--
-- A div of the class `side-by-side` is one figure of several such parts in a row. Its last paragraph
-- is the caption, and its `width` is that of the row, the space between the parts included.

local GAP = 40 -- between two parts of a row, in their pixels

local function part(image)
  local x, y, width, height = (image.attributes.crop or ""):match("^(%d+) (%d+) (%d+) (%d+)$")
  assert(x, image.src .. ": crop is not four numbers")
  local file = assert(io.open(image.src, "rb"))
  local size = pandoc.image.size(file:read("a"))
  file:close()
  local right, below = size.width - x - width, size.height - y - height
  assert(right >= 0 and below >= 0, image.src .. ": crop leaves the picture")
  -- TeX counts in points, at the resolution that the file gives.
  local across, down = 72 / size.dpi_horz, 72 / size.dpi_vert
  local trim = string.format("%.3f %.3f %.3f %.3f", x * across, below * down, right * across, y * down)
  return { src = image.src, trim = trim, width = tonumber(width) }
end

local function show(cut, share)
  return pandoc.RawInline("latex", string.format(
    "\\includegraphics[trim=%s,clip,width=%.4f\\linewidth]{%s}", cut.trim, share, cut.src))
end

local function share_of(element)
  local percent = (element.attributes.width or "100%"):match("^(%d+)%%$")
  assert(percent, "the width of a picture that is cropped is not in percent")
  return tonumber(percent) / 100
end

local function row(div)
  if not div.classes:includes("side-by-side") then
    return nil
  end
  local cuts, all = {}, 0
  div:walk({ Image = function(image)
    cuts[#cuts + 1] = part(image)
    all = all + cuts[#cuts].width
  end })
  all = all + GAP * (#cuts - 1)
  local share, shown = share_of(div), pandoc.List()
  for i, cut in ipairs(cuts) do
    if i > 1 then
      shown:insert(pandoc.RawInline("latex", string.format("\\hspace{%.4f\\linewidth}", share * GAP / all)))
    end
    shown:insert(show(cut, share * cut.width / all))
  end
  return pandoc.Figure({ pandoc.Plain(shown) }, { pandoc.Plain(div.content[#div.content].content) })
end

local function single(image)
  if image.attributes.crop then
    return show(part(image), share_of(image))
  end
end

if not FORMAT:match("latex") then
  return {}
end
-- The rows first: their pictures have no width of their own.
return { { Div = row }, { Image = single } }
