-- The head of the first page: the title, a table of labels and values, and the abstract.
--
-- The values are the document's metadata: title, author, student-id, course, instructor, date,
-- video and repository. Pandoc's own title block is left out, since it sets the author and the date
-- as centred lines without a label. The title and the author stay in the metadata of the
-- PDF, and `\reporttitle` (header.tex) keeps the title, the name and the number for the running
-- header.

local FIELDS = {
  { "author", "Name" },
  { "student-id", "Student ID" },
  { "course", "Course" },
  { "instructor", "Instructor" },
  { "date", "Date" },
  { "video", "Video" },
  { "repository", "Repository" },
}

local function latex(inlines)
  local text = pandoc.write(pandoc.Pandoc({ pandoc.Plain(inlines) }), "latex")
  return (text:gsub("%s+$", ""))
end

function Pandoc(doc)
  local meta = doc.meta
  if not FORMAT:match("latex") or not meta.title then
    return nil
  end
  local rows = pandoc.List()
  for _, field in ipairs(FIELDS) do
    local value = meta[field[1]]
    if value then
      rows:insert("\\textbf{" .. field[2] .. "} & : & " .. latex(value) .. " \\\\")
    end
  end
  local head = pandoc.List({
    pandoc.RawBlock("latex", "\\reporttitle{" .. latex(meta.title) .. "}{"
      .. latex(meta.author or {}) .. "}{" .. latex(meta["student-id"] or {}) .. "}"),
    pandoc.RawBlock("latex", "\\reportfields{" .. table.concat(rows, "\n") .. "}"),
  })
  if meta.abstract then
    head:insert(pandoc.RawBlock("latex", "\\section*{Abstract}"))
    head:extend(meta.abstract)
  end
  doc.blocks = head .. doc.blocks
  meta["title-meta"] = pandoc.utils.stringify(meta.title)
  meta["author-meta"] = pandoc.utils.stringify(meta.author or "")
  for _, name in ipairs({ "title", "author", "date", "abstract" }) do
    meta[name] = nil
  end
  return doc
end
