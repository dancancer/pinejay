import { Component, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { t } from "./i18n";

/** 某一页出错时只影响这一页，导航仍然可用。换页时由 key 重置。 */
export class Guard extends Component<{ children: ReactNode }, { broken: boolean }> {
  state = { broken: false };
  static getDerivedStateFromError() { return { broken: true }; }
  render() {
    return this.state.broken ? <div className="empty"><h2>{t.broken}</h2><Button variant="secondary" onClick={() => this.setState({ broken: false })}>{t.retry}</Button></div> : this.props.children;
  }
}
