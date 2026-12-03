# frozen_string_literal: true

# Run the stock `htmlproofer` CLI (same arguments) with a faster internal
# link check. Results are the same as the stock CLI's.
#
# 1. html-proofer 5.x checks each `#fragment` by running a full-document XPath
#    with a Ruby callback per node, so a page costs (hashes x nodes). Our big
#    daily posts have ~1.4k hashes and ~25k nodes, which made the check take
#    over an hour. Here each target page is scanned once into a Set of id/name
#    values, and each hash becomes a lookup: an exact, case-sensitive match on
#    `id` or `name`, for the raw and the URL-decoded hash.
# 2. For every distinct internal link, html-proofer builds a debug message
#    that calls `links.count` on the Hash of all links, even when debug output
#    is off. Hash#count walks the whole Hash, so the loop is quadratic; with
#    the tag pages (~78k distinct links) it ran for over 20 minutes. Here that
#    count returns the size directly.
#
# Usage: bundle exec ruby tools/htmlproofer.rb <htmlproofer args...>

require "html-proofer"
require "set"

module FastFragmentLookup
  private def hash_exists_in_html?(href_hash, html)
    # Hashes are checked one target file at a time, so caching only the
    # current document is enough and keeps earlier pages free to be GC'd.
    unless @fragment_doc.equal?(html)
      @fragment_doc = html
      @fragment_ids = Set.new
      html.xpath("//*[@id or @name]").each do |node|
        @fragment_ids << node["id"] if node["id"]
        @fragment_ids << node["name"] if node["name"]
      end
    end

    @fragment_ids.include?(href_hash) ||
      @fragment_ids.include?(Addressable::URI.unescape(href_hash))
  end
end

module FastLinkCount
  def run_internal_link_checker(links)
    links.define_singleton_method(:count) do |*args, &block|
      args.empty? && block.nil? ? size : super(*args, &block)
    end
    super
  end
end

internal = HTMLProofer::UrlValidator::Internal
{
  FastFragmentLookup => [:hash_exists_in_html?, "fast hash check"],
  FastLinkCount => [:run_internal_link_checker, "fast link count"],
}.each do |patch, (name, what)|
  if internal.private_method_defined?(name) || internal.method_defined?(name)
    internal.prepend(patch)
  else
    # Not `warn`: that is silenced under `ruby -W0`, and this should always show.
    $stderr.puts "tools/htmlproofer.rb: HTMLProofer::UrlValidator::Internal##{name} " \
                 "not found in html-proofer #{HTMLProofer::VERSION}; running without the #{what}."
  end
end

load Gem.bin_path("html-proofer", "htmlproofer")
