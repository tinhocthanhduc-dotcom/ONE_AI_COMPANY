// Shared page parts (UI consistency): every page starts with the same head, shows load errors the same way and
// groups content in panels. Server components; no client JS.

// Title row: h1 and one short line of what the page is for on the left, the page's main actions on the right.
export function PageHead({ title, intro, children }) {
  return (
    <div className="page-head">
      <div className="page-title">
        <h1>{title}</h1>
        {intro ? <p className="page-intro">{intro}</p> : null}
      </div>
      {children ? <div className="page-actions">{children}</div> : null}
    </div>
  );
}

// A failed load: 403 gets the page's own "who can see this" sentence, anything else the status code.
export function LoadError({ status, forbidden = "Anh/chị không có quyền xem trang này." }) {
  if (status === 200) return null;
  return <p role="alert">{status === 403 ? forbidden : `Không tải được (mã ${status}).`}</p>;
}

// One block of the page with its heading; `label` names it for screen readers when the heading is not plain text.
export function Panel({ title, actions, children, label, id }) {
  return (
    <section id={id} className="panel rev-block" aria-label={label || (typeof title === "string" ? title : undefined)}>
      {title || actions ? <div className="panel-head">{title ? <h2>{title}</h2> : null}{actions || null}</div> : null}
      {children}
    </section>
  );
}
