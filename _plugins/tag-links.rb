# frozen_string_literal: true

# Link the listed tags in the posts' "- **Tags**:" lines to their tag pages.
#
# The names and slugs come from _data/tag_index.json, which
# pipeline/tag_pages.py writes before the build (see
# pipeline/docs/tag-pages.md). The list changes every day, so the links are
# added at build time instead of being written into the posts. Off-list tags
# stay plain text; without the index the posts are left unchanged.

# Only cgi/escape: the rest of the cgi library leaves the default gems in Ruby 3.5.
require "cgi/escape"

module TagLinks
  TAGS_LINE = %r{(<li><strong>Tags</strong>: )(.*?)(</li>)}.freeze

  # kramdown escapes HTML and turns quotes, dashes and dots into typographic
  # characters (or their entities); undo both to get the name in the post.
  ENTITIES = {
    "&lsquo;" => "‘", "&rsquo;" => "’", "&ldquo;" => "“", "&rdquo;" => "”", "&ndash;" => "–",
    "&mdash;" => "—", "&hellip;" => "…", "&laquo;" => "«", "&raquo;" => "»",
  }.freeze
  TYPOGRAPHIC = {
    "‘" => "'", "’" => "'", "“" => '"', "”" => '"', "–" => "--", "—" => "---", "…" => "...",
    "«" => "<<", "»" => ">>",
  }.freeze

  def self.plain_name(html)
    text = CGI.unescapeHTML(html.gsub(/&[a-z]+;/) { |e| ENTITIES.fetch(e, e) })
    text.gsub(/[‘’“”–—…«»]/, TYPOGRAPHIC)
  end

  def self.link(content, slugs, base)
    content.gsub(TAGS_LINE) do
      head, names, tail = Regexp.last_match.captures
      linked = names.split(", ").map do |name|
        slug = slugs[plain_name(name)]
        slug ? %(<a href="#{base}/tags/#{slug}/">#{name}</a>) : name
      end
      "#{head}#{linked.join(', ')}#{tail}"
    end
  end
end

Jekyll::Hooks.register :posts, :post_convert do |post|
  slugs = post.site.data.dig("tag_index", "slugs")
  next unless slugs

  post.content = TagLinks.link(post.content, slugs, post.site.config["baseurl"].to_s)
end
