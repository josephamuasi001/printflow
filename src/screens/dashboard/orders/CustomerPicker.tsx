import { Search, UserPlus } from "lucide-react";
import { useEffect, useState } from "react";

import { listCustomers, SEARCH_MAX_LENGTH, type CustomerRecord } from "../../../api/customers";
import { FormError, type ErrorView } from "../../../components/Form";
import { CustomerForm } from "../customers/CustomerForm";

/** The customer an order is for, as far as the order screens need it. */
export interface CustomerChoice {
  id: string;
  full_name: string;
  phone: string | null;
}

interface Props {
  idPrefix: string;
  selected: CustomerChoice | null;
  onSelect: (customer: CustomerChoice | null) => void;
  /** customers.manage: offer "Add new customer" here. */
  canAddCustomers: boolean;
  explain: (error: unknown) => ErrorView;
}

const SEARCH_DELAY_MS = 300;
const RESULTS = 8;

/**
 * Find an active customer by name or phone, or add a new one without
 * leaving the order. Archived customers are not offered: the backend
 * refuses them for orders.
 *
 * Not placed inside another <form>: the "add customer" form is a form of its own.
 */
export function CustomerPicker({ idPrefix, selected, onSelect, canAddCustomers, explain }: Props) {
  const [query, setQuery] = useState("");
  const [results, setResults] = useState<CustomerRecord[] | null>(null);
  const [total, setTotal] = useState(0);
  const [error, setError] = useState<ErrorView | null>(null);
  const [adding, setAdding] = useState(false);

  useEffect(() => {
    const text = query.trim();
    if (!text) {
      setResults(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      listCustomers({ query: text, limit: RESULTS }, controller.signal).then(
        (page) => {
          setResults(page.customers);
          setTotal(page.total);
          setError(null);
        },
        (caught: unknown) => {
          if (caught instanceof DOMException && caught.name === "AbortError") return;
          setError(explain(caught));
        },
      );
    }, SEARCH_DELAY_MS);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [query, explain]);

  function choose(customer: CustomerChoice) {
    onSelect({ id: customer.id, full_name: customer.full_name, phone: customer.phone });
    setQuery("");
    setResults(null);
    setAdding(false);
  }

  if (selected) {
    return (
      <div className="picked-customer">
        <p>
          <strong>{selected.full_name}</strong>
          {selected.phone && <span className="muted"> · {selected.phone}</span>}
        </p>
        <button type="button" className="button button--secondary button--small" onClick={() => onSelect(null)}>
          Change customer
        </button>
      </div>
    );
  }

  if (adding) {
    return (
      <div className="picker-add">
        <h3>New customer</h3>
        <CustomerForm
          explain={explain}
          onSaved={(result) => choose(result.customer)}
          onCancel={() => setAdding(false)}
        />
      </div>
    );
  }

  return (
    <div className="picker">
      <div className="picker__row">
        <div className="search-box">
          <Search aria-hidden="true" size={16} className="search-box__icon" />
          <label htmlFor={`${idPrefix}_customer_search`} className="visually-hidden">
            Find a customer
          </label>
          <input
            id={`${idPrefix}_customer_search`}
            type="search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Find a customer by name or phone number"
            maxLength={SEARCH_MAX_LENGTH}
            autoComplete="off"
            spellCheck={false}
          />
        </div>
        {canAddCustomers && (
          <button type="button" className="button button--secondary button--icon" onClick={() => setAdding(true)}>
            <UserPlus aria-hidden="true" size={16} />
            Add new customer
          </button>
        )}
      </div>
      <FormError error={error} />
      {results !== null && results.length === 0 && (
        <p className="muted" role="status">
          No active customer matches. {canAddCustomers && "Use Add new customer, or check the spelling."}
        </p>
      )}
      {results !== null && results.length > 0 && (
        <ul className="picker__results">
          {results.map((customer) => (
            <li key={customer.id}>
              <button type="button" className="picker__result" onClick={() => choose(customer)}>
                <strong>{customer.full_name}</strong>
                <span className="muted">{customer.phone}</span>
              </button>
            </li>
          ))}
          {total > results.length && (
            <li className="muted picker__more">
              {total - results.length} more match. Type more of the name or number.
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
