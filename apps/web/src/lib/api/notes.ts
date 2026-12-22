import { request } from "./client";

export interface PersonalNoteSummary {
  content_node_id: string;
  excerpt: string;
  updated_at: string | null;
}

export interface PersonalNoteListResponse {
  course_id: string;
  items: PersonalNoteSummary[];
}

export interface PersonalChapterNote {
  course_id: string;
  content_node_id: string;
  markdown: string;
  exists: boolean;
  updated_at: string | null;
}

export interface DeletePersonalNoteResponse {
  deleted: boolean;
  course_id: string;
  content_node_id: string;
}

export async function listPersonalNotes(courseId: string): Promise<PersonalNoteListResponse> {
  return request(`/notes/personal/${courseId}`);
}

export async function getPersonalNote(
  courseId: string,
  nodeId: string,
): Promise<PersonalChapterNote> {
  return request(`/notes/personal/${courseId}/by-node/${nodeId}`);
}

export async function savePersonalNote(
  courseId: string,
  nodeId: string,
  markdown: string,
): Promise<PersonalChapterNote> {
  return request(`/notes/personal/${courseId}/by-node/${nodeId}`, {
    method: "PUT",
    body: JSON.stringify({ markdown }),
  });
}

export async function deletePersonalNote(
  courseId: string,
  nodeId: string,
): Promise<DeletePersonalNoteResponse> {
  return request(`/notes/personal/${courseId}/by-node/${nodeId}`, {
    method: "DELETE",
  });
}
