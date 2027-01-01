import { $, state } from './state.js';

export function buildTreeDom(nodes, depth) {
  const branch = document.createElement('div');
  branch.className = 'vie-tree-branch';
  for (const node of nodes || []) {
    const wrap = document.createElement('div');
    wrap.className = 'vie-tree-node';

    const line = document.createElement('div');
    line.className = node.is_missing ? 'vie-tree-line is-missing' : 'vie-tree-line';

    const author = document.createElement('strong');
    author.textContent = node.author || '匿名';
    line.append(author);

    if (node.is_up) {
      const up = document.createElement('span');
      up.className = 'vie-meta-pill';
      up.style.marginLeft = '5px';
      up.textContent = 'UP主';
      line.append(up);
    }
    if (node.is_louzhu) {
      const lz = document.createElement('span');
      lz.className = 'vie-meta-pill is-neutral';
      lz.style.marginLeft = '5px';
      lz.textContent = '楼主';
      line.append(lz);
    }

    if (!node.is_missing) {
      const meta = document.createElement('span');
      meta.className = 'vie-tree-meta';
      meta.textContent = `赞 ${Number(node.likes || 0)}${node.location ? ` · ${node.location}` : ''}`;
      line.append(meta);
    }

    const content = document.createTextNode(`：${node.content || ''}`);
    line.append(content);
    wrap.append(line);

    if (Array.isArray(node.children) && node.children.length > 0 && depth < 8) {
      wrap.append(buildTreeDom(node.children, depth + 1));
    }
    branch.append(wrap);
  }
  return branch;
}

export function renderComments(comments) {
  const list = $('commentList');
  const empty = $('commentsEmpty');
  const all = Array.isArray(comments) ? comments : [];
  const shown = state.commentFilter === 'ai' ? all.filter((c) => c.ai_keep !== false) : all;
  if (!shown.length) {
    list.replaceChildren();
    empty.hidden = false;
    empty.textContent = all.length > 0
      ? '当前 AI 精选筛选结果为空，可切回「全部原始评论」或调整免费 API 节点重筛。'
      : '暂无热门评论（可能为非 B 站视频、游客受限、评论区关闭或触发风控跳过；可点击上方「重新爬取评论」）。';
    return;
  }

  empty.hidden = true;
  const cards = shown.map((c) => {
    const card = document.createElement('article');
    card.className = c.ai_keep === false ? 'vie-comment-card is-filtered' : 'vie-comment-card';

    const head = document.createElement('div');
    head.className = 'vie-comment-head';

    const author = document.createElement('span');
    author.className = 'vie-comment-author';
    author.textContent = c.author || '匿名';
    head.append(author);

    if (c.is_top) {
      const topPill = document.createElement('span');
      topPill.className = 'vie-meta-pill';
      topPill.textContent = '置顶';
      head.append(topPill);
    }
    if (c.is_up) {
      const upPill = document.createElement('span');
      upPill.className = 'vie-meta-pill';
      upPill.textContent = 'UP主';
      head.append(upPill);
    }
    if (c.is_featured_thread) {
      const featPill = document.createElement('span');
      featPill.className = 'vie-meta-pill is-featured';
      featPill.textContent = '精品讨论';
      head.append(featPill);
    }
    if (Array.isArray(c.ai_tags)) {
      for (const t of c.ai_tags) {
        const tp = document.createElement('span');
        tp.className = 'vie-meta-pill';
        tp.textContent = String(t);
        head.append(tp);
      }
    }

    const likePill = document.createElement('span');
    likePill.className = 'vie-meta-pill is-neutral';
    likePill.textContent = `赞 ${Number(c.likes || 0)}`;
    head.append(likePill);

    const rcount = Number(c.rcount || 0);
    const fetched = Number(c.fetched_replies || (Array.isArray(c.replies) ? c.replies.length : 0));
    if (rcount > 0) {
      const rcPill = document.createElement('span');
      rcPill.className = 'vie-meta-pill is-neutral';
      rcPill.textContent = `共 ${rcount} 条回复（已抓 ${fetched} 条）`;
      head.append(rcPill);
    }

    if (c.location) {
      const locSpan = document.createElement('span');
      locSpan.className = 'vie-muted-inline';
      locSpan.textContent = c.location;
      head.append(locSpan);
    }

    const body = document.createElement('p');
    body.className = 'vie-comment-body';
    body.textContent = c.content || '';
    card.append(head, body);
    if (c.ai_reason) {
      const rp = document.createElement('div');
      rp.className = 'vie-ai-reason';
      rp.textContent = `AI 筛选说明：${c.ai_reason}`;
      card.append(rp);
    }

    const treeData = Array.isArray(c.reply_tree) && c.reply_tree.length > 0
      ? c.reply_tree
      : (Array.isArray(c.replies) ? c.replies : []);

    if (treeData.length > 0) {
      const treeWrap = buildTreeDom(treeData, 1);
      if (treeData.length > 4) {
        treeWrap.hidden = true;
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'vie-tree-toggle';
        toggle.textContent = `展开对话树（${treeData.length} 个分支 / ${fetched} 条已抓）`;
        toggle.addEventListener('click', () => {
          treeWrap.hidden = !treeWrap.hidden;
          toggle.textContent = treeWrap.hidden
            ? `展开对话树（${treeData.length} 个分支 / ${fetched} 条已抓）`
            : '收起对话树';
        });
        card.append(toggle, treeWrap);
      } else {
        card.append(treeWrap);
      }
    }
    return card;
  });

  list.replaceChildren(...cards);
}
